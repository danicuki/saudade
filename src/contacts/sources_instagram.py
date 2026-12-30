"""Import the Instagram "Download your information" export into the common format.

Accepts the three archive shapes Meta has delivered over the years, detected from the
contents of `sources/instagram/*.zip` rather than filenames:
- Layout A (`json_folders`): current Meta Accounts Center JSON export with folders
  (`personal_information/`, `connections/`, `your_instagram_activity/`, with or without
  an outer wrapper folder, plus the transitional 2020-2022 folder names).
- Layout B (`json_legacy`): 2018-2020 flat JSON export at the root (`profile.json`,
  `connections.json`, `messages.json`, `contacts.json`, `comments.json`, `likes.json`).
- Layout C (`html_folders`): Meta Accounts Center HTML export using the same folder tree
  as Layout A and the `_a6-g` markup family shared with `sources_facebook`. A record is a
  `<section>` in some downloads and a `<div>` in others; its date is a `<footer>` or a
  closing `_a6-o` line; a labelled row has two cells, or one cell with the value inside.

Multi-part downloads split across several `.zip` files are merged as one logical export,
and an import that would wipe previously imported conversations or followers with none
is refused (a split part is missing). Everything is parsed before touching SQLite, and
all writes happen inside a single transaction.

Identities and people:
- Known `@username` accounts use the stable identity `("instagram", username)` with one
  card holding `nickname=username` and `name=display_name` when known.
- In Layout A/C direct messages, participants are written by display name rather than
  `@username`. A participant is linked to a `@username` only when unambiguous without
  guessing: the display name itself matches a known `@username`, or a one-to-one thread
  folder `<slug>_<id>` names a known `@username` (or carries handle punctuation `.`/`_`
  absent from the display name). Otherwise the participant enters by display name as
  `("instagram", "name:" + fb_key(name))`, leaving cross-source name matching to
  `people.py`.
- Blocked accounts emit `social_events` with `kind='block'`, which `settings.py`'s
  generic `blocked_as_do_not_contact` preference automatically treats as "do not contact".

Console output prints aggregate counts only, never personal names, handles, or text.
"""

from __future__ import annotations

import json
import posixpath
import re
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, i18n, paths, sources_facebook as fb, voice
from .phones import normalize_phone

_DEFAULT_SOURCES = paths.SOURCES
SOURCES = paths.SOURCES

DOWNLOAD_DAYS = fb.DOWNLOAD_DAYS
PART_OVERLAP = fb.PART_OVERLAP

# --- text, usernames, dates ------------------------------------------------------------

# Meta's JSON exporter writes UTF-8 bytes decoded as Latin-1 ("Jo\u00c3\u00a3o",
# "Reagiu com \u00e2\u009d\u00a4\u00ef\u00b8\u008f", "\u00f0\u009f\u0098\u0080").
_LATIN1_UTF8_RE = re.compile(
    r"[\u00c2-\u00df][\u0080-\u00bf]"
    r"|[\u00e0-\u00ef][\u0080-\u00bf]{2}"
    r"|[\u00f0-\u00f4][\u0080-\u00bf]{3}"
    r"|â€"
)

_HANDLE_RE = re.compile(r"^[a-z0-9._]{1,30}$")
_HREF_USER_RE = re.compile(
    r"(?:https?://)?(?:www\.)?instagram\.com/(?:_u/)?([A-Za-z0-9._]{1,30})(?:[/?#]|$)",
    re.I,
)
_NON_USER_SLUGS = frozenset({
    "_u", "p", "reel", "reels", "stories", "tv", "explore", "accounts", "direct",
    "about", "legal", "privacy", "instagram", "instagramuser", "deleted", "__deleted__",
})

PLACEHOLDERS = fb.PLACEHOLDERS | {
    fb.fb_key(n)
    for n in (
        "Instagrammer", "Usuário do Instagram", "Utilizador do Instagram",
        "Instagram User", "Instagram", "Deleted Account", "Conta excluída",
        "Meta AI",
    )
}


def _sources_dir() -> Path:
    return SOURCES if SOURCES != _DEFAULT_SOURCES else paths.SOURCES


def fix_text(text: str | None) -> str:
    """Repair Meta's UTF-8-as-Latin-1 mojibake while leaving valid Unicode untouched."""
    if not text:
        return ""
    out = fb.fix_text(text)
    if not _LATIN1_UTF8_RE.search(out):
        return out
    for codec in ("latin-1", "cp1252"):
        try:
            return out.encode(codec).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return out


def clean_key(label: str | None) -> str:
    """Accent-free lowercase key for matching localized Meta field labels."""
    s = unicodedata.normalize("NFKD", fix_text(label or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(s.split()).strip(" :")


def is_placeholder(name: str | None) -> bool:
    key = fb.fb_key(fix_text(name or ""))
    if not key or key in PLACEHOLDERS:
        return True
    compact = key.replace(" ", "")
    return compact in ("instagramuser", "usuariodoinstagram", "facebookuser", "deletedaccount", "contaexcluida")


def clean_username(raw: str | None) -> str | None:
    """Canonical lowercase Instagram handle (without `@`), or `None` if not a valid handle."""
    text = fix_text(raw or "").strip()
    if not text or " " in text:
        return None
    if text.startswith(("http://", "https://", "www.instagram.com", "instagram.com")):
        return username_from_href(text)
    cand = text.lstrip("@").lower()
    if not cand or cand in _NON_USER_SLUGS or not _HANDLE_RE.fullmatch(cand):
        return None
    if not any(c.isalnum() for c in cand):
        return None
    if is_placeholder(cand):
        return None
    return cand


def username_from_href(href: str | None) -> str | None:
    m = _HREF_USER_RE.search((href or "").strip())
    return clean_username(m.group(1)) if m else None


def _int_ts(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        n = int(value)
        return n if n > 0 else None
    s = str(value).strip()
    if s.isdigit():
        n = int(s)
        return n if n > 0 else None
    return _iso_ts(s)


def _ms_ts(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        n = int(value)
        return (n // 1000) if n > 10_000_000_000 else (n if n > 0 else None)
    s = str(value).strip()
    if s.isdigit():
        n = int(s)
        return (n // 1000) if n > 10_000_000_000 else (n if n > 0 else None)
    return _iso_ts(s)


def _iso_ts(text: str | None) -> int | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = int(dt.timestamp())
    return ts if ts > 0 else None


# --- canonical paths & archive layout --------------------------------------------------

LEGACY_ROOT_FILES = frozenset({
    "profile.json", "connections.json", "messages.json",
    "contacts.json", "comments.json", "likes.json",
})

_ANCHOR_DIRS = frozenset({
    "your_instagram_activity", "personal_information", "account_information",
    "connections", "followers_and_following", "story_interactions",
    "story_activities", "logged_information",
})
_TOP_ONLY_DIRS = frozenset({"messages", "comments", "likes", "contacts"})
_FB_REJECT_DIRS = frozenset({"your_facebook_activity"})


def _is_macos_junk(member_name: str) -> bool:
    norm = member_name.replace("\\", "/").lstrip("/")
    return norm.startswith("__MACOSX/") or Path(norm).name.startswith("._")


def canonical_member_path(member_name: str) -> str | None:
    """Strip an optional outer wrapper directory from a zip member path; `None` for non-Instagram/junk."""
    norm = member_name.replace("\\", "/").strip("/")
    if not norm or member_name.endswith(("/", "\\")) or _is_macos_junk(norm):
        return None
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return None
    lower_parts = [p.lower() for p in parts]
    if any(p in _FB_REJECT_DIRS for p in lower_parts):
        return None
    # Reject Facebook's profile & friends folders so mixed Meta zips never leak Facebook into Instagram.
    joined_low = "/".join(lower_parts)
    if (
        "personal_information/profile_information/" in joined_low
        or "connections/friends/" in joined_low
        or "connections/followers/people_who_followed_you" in joined_low
        or "connections/followers/who_you've_followed" in joined_low
    ):
        return None

    for idx, seg in enumerate(lower_parts[:-1]):
        if seg in _ANCHOR_DIRS:
            return "/".join(parts[idx:])
    for idx in (0, 1):
        if idx < len(lower_parts) - 1 and lower_parts[idx] in _TOP_ONLY_DIRS:
            return "/".join(parts[idx:])
    if len(parts) in (1, 2) and lower_parts[-1] in LEGACY_ROOT_FILES:
        return lower_parts[-1]
    return None


# Connection files in Layout A (.json) and Layout C (.html).
_CONN_FILE_RE = re.compile(
    r"^(?:connections/)?followers_and_following/(?P<stem>[a-z0-9_']+?)(?:_\d+)?\.(?P<ext>json|html)$",
    re.I,
)
_CONN_KIND_MAP: dict[str, tuple[str, str] | None] = {
    "followers": ("follower", "in"),
    "following": ("follow", "out"),
    "following_hashtags": None,
    "hashtags": None,
    "close_friends": ("close_friend", "out"),
    "blocked_profiles": ("block", "out"),
    "blocked_accounts": ("block", "out"),
    "blocked_users": ("block", "out"),
    "follow_requests_you've_received": ("follow_request", "in"),
    "received_follow_requests": ("follow_request", "in"),
    "pending_follow_requests": ("follow_request", "out"),
    "recent_follow_requests": ("follow_request", "out"),
    "sent_follow_requests": ("follow_request", "out"),
    "recently_unfollowed_profiles": ("unfollow", "out"),
    "recently_unfollowed_accounts": ("unfollow", "out"),
    "unfollowed_profiles": ("unfollow", "out"),
    "restricted_profiles": ("restrict", "out"),
    "restricted_accounts": ("restrict", "out"),
    "hide_story_from": ("hide_story", "out"),
    "removed_suggestions": None,
    "dismissed_suggested_users": None,
    "accounts_you've_favorited": ("follow", "out"),
}

_PROFILE_JSON_PATHS = (
    "personal_information/personal_information/personal_information.json",
    "personal_information/personal_information/instagram_profile_information.json",
    "personal_information/personal_information.json",
    "account_information/personal_information.json",
)
_PROFILE_HTML_PATHS = (
    "personal_information/personal_information/personal_information.html",
    "personal_information/personal_information/instagram_profile_information.html",
    "personal_information/personal_information.html",
    "account_information/personal_information.html",
)
_CONTACTS_JSON_PATHS = (
    "connections/contacts/synced_contacts.json",
    "contacts/synced_contacts.json",
)
_CONTACTS_HTML_PATHS = (
    "connections/contacts/synced_contacts.html",
    "contacts/synced_contacts.html",
)
_MSG_JSON_RE = re.compile(
    r"^(?:your_instagram_activity/)?messages/"
    r"(?P<thread>(?:inbox|message_requests|archived_threads|filtered_threads|e2ee_cutover)/[^/]+)/"
    r"message_(?P<n>\d+)\.json$",
    re.I,
)
_MSG_HTML_RE = re.compile(
    r"^(?:your_instagram_activity/)?messages/"
    r"(?P<thread>(?:inbox|message_requests|archived_threads|filtered_threads|e2ee_cutover)/[^/]+)/"
    r"message_(?P<n>\d+)\.html$",
    re.I,
)
_COMMENTS_JSON_RE = re.compile(
    r"^(?:your_instagram_activity/)?comments/(?:post_comments|reels_comments)(?:_\d+)?\.json$",
    re.I,
)
_COMMENTS_HTML_RE = re.compile(
    r"^(?:your_instagram_activity/)?comments/(?:post_comments|reels_comments)(?:_\d+)?\.html$",
    re.I,
)
_LIKES_JSON_RE = re.compile(
    r"^(?:your_instagram_activity/)?likes/(?:liked_posts|liked_comments)(?:_\d+)?\.json$",
    re.I,
)
_LIKES_HTML_RE = re.compile(
    r"^(?:your_instagram_activity/)?likes/(?:liked_posts|liked_comments)(?:_\d+)?\.html$",
    re.I,
)
_STORY_JSON_RE = re.compile(
    r"^(?:your_instagram_activity/)?(?:story_interactions|story_activities)/(?P<stem>[a-z0-9_]+?)(?:_\d+)?\.json$",
    re.I,
)
_STORY_HTML_RE = re.compile(
    r"^(?:your_instagram_activity/)?(?:story_interactions|story_activities)/(?P<stem>[a-z0-9_]+?)(?:_\d+)?\.html$",
    re.I,
)


def is_recognized_canonical_path(cpath: str) -> str | None:
    """Return layout code (`'json_folders'`, `'json_legacy'`, `'html_folders'`) if `cpath` is a known Instagram file."""
    low = cpath.lower()
    if low in LEGACY_ROOT_FILES:
        return "json_legacy"
    if (
        low in _PROFILE_JSON_PATHS
        or low in _CONTACTS_JSON_PATHS
        or _MSG_JSON_RE.match(cpath)
        or _COMMENTS_JSON_RE.match(cpath)
        or _LIKES_JSON_RE.match(cpath)
        or _STORY_JSON_RE.match(cpath)
    ):
        return "json_folders"
    if (
        low in _PROFILE_HTML_PATHS
        or low in _CONTACTS_HTML_PATHS
        or _MSG_HTML_RE.match(cpath)
        or _COMMENTS_HTML_RE.match(cpath)
        or _LIKES_HTML_RE.match(cpath)
        or _STORY_HTML_RE.match(cpath)
    ):
        return "html_folders"
    if m := _CONN_FILE_RE.match(cpath):
        return "json_folders" if m["ext"].lower() == "json" else "html_folders"
    return None


# --- a download part with media only --------------------------------------------------

_MEDIA_EXT = frozenset({
    "jpg", "jpeg", "png", "webp", "heic", "gif", "mp4", "mov", "m4a", "mp3", "aac", "opus", "ogg", "wav",
})
# Folders under `media/` that only an Instagram download has (`media/posts` alone could be anything).
_IG_ONLY_MEDIA_DIRS = frozenset({"reels", "stories", "igtv", "archived_posts"})
_THREAD_BOXES = frozenset({"inbox", "message_requests", "archived_threads", "filtered_threads", "e2ee_cutover"})


def media_only_summary(member_names) -> dict | None:
    """Counts for an Instagram download that holds photos, videos and voice clips but none of
    the files the importer reads (no conversations, no follower lists).

    `None` when the names are not Instagram's own, when Facebook folders are mixed in, or when
    at least one data file is there. Counts only: no member name leaves this function.
    """
    activity = False
    ig_media_dirs: set[str] = set()
    media_files = voice_files = 0
    thread_folders: set[tuple[str, str]] = set()
    for raw in member_names:
        norm = raw.replace("\\", "/").strip("/")
        if not norm or raw.endswith(("/", "\\")) or _is_macos_junk(norm):
            continue
        parts = [seg.lower() for seg in norm.split("/") if seg]
        if any(seg in _FB_REJECT_DIRS for seg in parts):
            return None
        cpath = canonical_member_path(raw)
        if cpath is not None and is_recognized_canonical_path(cpath) is not None:
            return None
        head = parts[:2]
        if "your_instagram_activity" in head:
            activity = True
        if "media" in head:
            at = head.index("media")
            if len(parts) > at + 2 and parts[at + 1] in _IG_ONLY_MEDIA_DIRS:
                ig_media_dirs.add(parts[at + 1])
        if "." in parts[-1] and parts[-1].rsplit(".", 1)[1] in _MEDIA_EXT:
            media_files += 1
        for at, seg in enumerate(parts[:-2]):
            if seg in _THREAD_BOXES and at and parts[at - 1] == "messages":
                thread_folders.add((seg, parts[at + 1]))
                if parts[-2] == "audio":
                    voice_files += 1
                break
    if not activity and len(ig_media_dirs) < 2:
        return None
    return {"media_files": media_files, "conversation_folders": len(thread_folders), "voice_files": voice_files}


# --- opening one or more export zips ---------------------------------------------------


def find_export(folder: Path | None = None) -> list[Path]:
    """Newest download's `.zip` files in `sources/instagram/`, newest first; `[]` if none."""
    base = folder if folder is not None else (_sources_dir() / "instagram")
    if not base.is_dir():
        return []
    zips = sorted(base.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not zips:
        return []
    newest = zips[0].stat().st_mtime
    return [p for p in zips if p.stat().st_mtime >= newest - DOWNLOAD_DAYS * 86400]


class Export:
    """Logical union of one or more `.zip` parts of a single Instagram download."""

    def __init__(self, paths_in: Path | list[Path]):
        zip_paths = [paths_in] if isinstance(paths_in, Path) else list(paths_in)
        self.path = zip_paths[0]
        self.zips: list[zipfile.ZipFile] = []
        self.skipped = 0
        # canonical_path -> list[(ZipFile, raw_member_name)] (newest first; most files have 1,
        # while multi-part downloads keep distinct canonical paths across zips).
        self._where: dict[str, tuple[zipfile.ZipFile, str]] = {}
        raw_names: list[str] = []
        try:
            for zp in zip_paths:
                z = zipfile.ZipFile(zp)
                canon_files: list[tuple[str, str]] = []
                for raw_name in z.namelist():
                    cpath = canonical_member_path(raw_name)
                    if cpath is not None:
                        canon_files.append((cpath, raw_name))
                raw_non_dir = [n for n in z.namelist() if not n.endswith("/") and not _is_macos_junk(n)]
                if self.zips and canon_files and (
                    sum(c in self._where for c, _ in canon_files) > PART_OVERLAP * len(canon_files)
                ):
                    self.skipped += 1
                    z.close()
                    continue
                if not canon_files and self.zips and raw_non_dir:
                    # Unrelated or empty extra zip in folder
                    z.close()
                    continue
                self.zips.append(z)
                raw_names.extend(raw_non_dir)
                for cpath, raw_name in canon_files:
                    self._where.setdefault(cpath, (z, raw_name))
        except BaseException:
            self.close()
            raise

        self.names = list(self._where)
        self.layouts = sorted({
            lay for name in self.names if (lay := is_recognized_canonical_path(name)) is not None
        })
        # Photos, videos and voice clips with none of the files read here: said as such, with counts.
        self.media_only = None if self.layouts else media_only_summary(raw_names)
        self.tz = self._timezone()

    def close(self) -> None:
        while self.zips:
            z = self.zips.pop()
            try:
                z.close()
            except OSError:
                pass

    def __enter__(self) -> Export:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def read_bytes(self, cpath: str) -> bytes | None:
        hit = self._where.get(cpath)
        if hit is None:
            # Case-insensitive lookup fallback
            low = cpath.lower()
            hit = next((v for k, v in self._where.items() if k.lower() == low), None)
        return hit[0].read(hit[1]) if hit is not None else None

    def read_json(self, cpath: str):
        raw = self.read_bytes(cpath)
        if raw is None:
            return None
        return json.loads(raw.decode("utf-8-sig"))

    def page(self, cpath: str) -> fb.Node | None:
        raw = self.read_bytes(cpath)
        return fb.parse_html(raw) if raw is not None else None

    def store_voice_uri(
        self, uri: str | None, page_cpath: str | None, sources_dir: Path
    ) -> tuple[str, str, str, int] | None:
        """Resolve an audio `uri` (from JSON `audio_files` or HTML `<audio src>`) inside the export zips."""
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

        candidates: list[str] = []
        canon = canonical_member_path(norm)
        if canon:
            candidates.append(canon)
        if norm not in candidates:
            candidates.append(norm)
        if norm.startswith("your_instagram_activity/"):
            stripped = norm.removeprefix("your_instagram_activity/")
            if stripped and stripped not in candidates:
                candidates.append(stripped)
        else:
            pref = f"your_instagram_activity/{norm}"
            if pref not in candidates:
                candidates.append(pref)
        if page_cpath:
            rel_to_page = posixpath.normpath(posixpath.join(posixpath.dirname(page_cpath), raw)).lstrip("/")
            if rel_to_page and not rel_to_page.startswith("../") and rel_to_page not in candidates:
                candidates.append(rel_to_page)

        hit: tuple[zipfile.ZipFile, str] | None = None
        for cand in candidates:
            hit = self._where.get(cand)
            if hit is not None:
                break
        if hit is None:
            low_cands = {c.lower() for c in candidates}
            hit = next((v for k, v in self._where.items() if k.lower() in low_cands), None)
        if hit is None:
            return None

        z, raw_member = hit
        try:
            info = z.getinfo(raw_member)
            if not (0 < info.file_size <= voice.MAX_FILE_BYTES):
                return None
            with z.open(info) as zfp:
                return voice.try_store(zfp, ext, sources_dir=sources_dir)
        except (KeyError, OSError, zipfile.BadZipFile):
            return None

    def _timezone(self):
        root = self.page("logged_information/location/timezone.html")
        for _label, value, _row in _labelled(root) if root else []:
            try:
                return ZoneInfo(value)
            except (ValueError, KeyError, OSError):
                continue
        return timezone.utc


# --- owner profile ---------------------------------------------------------------------

_PROFILE_USERNAME_KEYS = frozenset({
    "username", "nome de usuario", "nome de utilizador", "nombre de usuario",
    "nome utente", "nom d'utilisateur", "benutzername",
})
_PROFILE_NAME_KEYS = frozenset({"name", "nome", "nombre", "nom", "full name", "nome completo"})
_PROFILE_EMAIL_KEYS = frozenset({
    "email", "e-mail", "email address", "endereco de e-mail", "endereco de email",
    "correo electronico", "indirizzo e-mail", "indirizzo email",
})
_KNOWN_PROFILE_MAP_KEYS = _PROFILE_USERNAME_KEYS | _PROFILE_NAME_KEYS | _PROFILE_EMAIL_KEYS | frozenset({
    "phone number", "numero de telefone", "telefone", "phone", "phone confirmed",
    "phone confirmation method", "gender", "genero", "date of birth", "data de nascimento",
    "bio", "biografia", "website", "site", "private account", "conta privada",
    # rows of the HTML profile pages that say nothing about who the owner is
    "profile photo", "phone number confirmed", "contact syncing", "first country code",
    "has shared live video", "last login", "last logout", "first story time", "last story time",
    "emoji pong high score",
})


def parse_owner_profile(export: Export, unknown_keys: _KeyNames | None = None) -> dict[str, str]:
    """Extract `{'username': ..., 'name': ..., 'email': ...}` from JSON (A/B) or HTML (C)."""
    from .sources import _email

    username = ""
    name = ""
    email = ""

    def _apply_kv(raw_k: str, raw_v: str, href: str = "") -> None:
        nonlocal username, name, email
        ck = clean_key(raw_k)
        val = fix_text(raw_v).strip()
        if ck in _PROFILE_USERNAME_KEYS:
            u = clean_username(val) or username_from_href(href)
            if u and not username:
                username = u
        elif ck in _PROFILE_NAME_KEYS:
            if val and not is_placeholder(val) and not name:
                name = " ".join(val.split())
        elif ck in _PROFILE_EMAIL_KEYS:
            em = _email(val)
            if em and not email:
                email = em
        elif unknown_keys is not None and ck and ck not in _KNOWN_PROFILE_MAP_KEYS:
            unknown_keys.add(f"profile.string_map_data.{raw_k}")

    # 1. Layout A JSON
    for ppath in _PROFILE_JSON_PATHS:
        data = export.read_json(ppath)
        if data is None:
            continue
        entries = []
        if isinstance(data, dict):
            if isinstance(data.get("profile_user"), list):
                entries.extend(x for x in data["profile_user"] if isinstance(x, dict))
            else:
                entries.append(data)
        elif isinstance(data, list):
            entries.extend(x for x in data if isinstance(x, dict))
        for entry in entries:
            smap = entry.get("string_map_data")
            if isinstance(smap, dict):
                for k, v in smap.items():
                    if isinstance(v, dict):
                        _apply_kv(str(k), str(v.get("value") or ""), str(v.get("href") or ""))
            for k, v in entry.items():
                if isinstance(v, str):
                    _apply_kv(str(k), v)

    # 2. Layout B legacy profile.json
    legacy = export.read_json("profile.json")
    if isinstance(legacy, dict):
        for k, v in legacy.items():
            if isinstance(v, str):
                _apply_kv(str(k), v)

    # 3. Layout C HTML
    if not (username or name):
        for hpath in _PROFILE_HTML_PATHS:
            root = export.page(hpath)
            if root is None:
                continue
            for tr in root.find_all("tr"):
                th, td = tr.child("th"), tr.child("td")
                if th is not None and td is not None:
                    href = next((a.attrs.get("href", "") for a in td.find_all("a")), "")
                    _apply_kv(th.text(), td.text(), href)
            for lbl, val, row in _labelled(root):
                href = next((a.attrs.get("href", "") for a in row.find_all("a")), "")
                _apply_kv(lbl, val, href)

    return {"username": username, "name": name, "email": email}


# --- social signals (connections, comments, likes, story interactions) -----------------

STRONG_SOCIAL_KINDS = frozenset({"follower", "follow", "close_friend", "follow_request", "block"})
WEAK_SOCIAL_KINDS = frozenset({"like", "comment", "unfollow", "restrict", "hide_story"})

_KNOWN_CONN_WRAPPER_KEYS = frozenset({
    "relationships_followers",
    "relationships_following",
    "relationships_following_hashtags",
    "relationships_close_friends",
    "relationships_blocked_users",
    "relationships_follow_requests_sent",
    "relationships_follow_requests_received",
    "relationships_permanent_follow_requests",
    "relationships_unfollowed_users",
    "relationships_restricted_users",
    "relationships_hide_stories_from",
    "relationships_dismissed_suggested_users",
    "relationships_feed_favorites",
})

_LEGACY_CONN_MAP: dict[str, tuple[str, str] | None] = {
    "followers": ("follower", "in"),
    "following": ("follow", "out"),
    "close_friends": ("close_friend", "out"),
    "blocked_users": ("block", "out"),
    "follow_requests_sent": ("follow_request", "out"),
    "follow_requests_received": ("follow_request", "in"),
    "restricted_users": ("restrict", "out"),
    "hashtags_following": None,
    "dismissed_suggested_users": None,
}

_COMMENT_OWNER_KEYS = frozenset({
    "media owner", "dono da midia", "proprietario da midia", "proprietario de midia",
    "propietario del contenido multimedia", "proprietario del file multimediale",
    "author", "autor", "post author", "reel owner", "auteur du contenu", "medieninhaber",
})
_COMMENT_META_KEYS = _COMMENT_OWNER_KEYS | frozenset({
    "comment", "comentario", "time", "hora", "data", "date", "timestamp",
    "media", "midia", "post", "url",
})
_ACCOUNT_ROW_KEYS = _PROFILE_USERNAME_KEYS | _COMMENT_OWNER_KEYS   # a row whose value is an account



def _extract_string_list_entries(payload, *, wrapper_domain: str = "",
                                 unknown_keys: _KeyNames | None = None) -> list[tuple[str, int | None]]:
    """Extract `(username, ts)` pairs from Meta's `[{title, string_list_data: [{href, value, timestamp}]}]`."""
    items: list = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for k, v in payload.items():
            if unknown_keys is not None and wrapper_domain and k not in _KNOWN_CONN_WRAPPER_KEYS:
                if not k.startswith(("likes_", "story_activities_", "comments_")):
                    unknown_keys.add(f"{wrapper_domain}.{k}")
            if isinstance(v, list):
                items.extend(v)
    out: list[tuple[str, int | None]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title_user = clean_username(item.get("title"))
        slist = item.get("string_list_data")
        if isinstance(slist, list) and slist:
            for d in slist:
                if not isinstance(d, dict):
                    continue
                user = (
                    title_user
                    or clean_username(d.get("value"))
                    or username_from_href(d.get("href"))
                )
                ts = _int_ts(d.get("timestamp"))
                if user:
                    out.append((user, ts))
        elif title_user:
            out.append((title_user, _int_ts(item.get("timestamp"))))
    return out


def _records(root: fb.Node | None) -> list[fb.Node]:
    """The records of an HTML page. Meta wraps each one in an element of class `_a6-g`: a
    <section> in some downloads and a <div> in others. A record can hold smaller ones (a liked
    post holds its owner's card): only the outer ones are returned."""
    if root is None:
        return []
    out = []
    for node in root.find_all(None, "_a6-g"):
        parent = node.parent
        while parent is not None and "_a6-g" not in parent.classes:
            parent = parent.parent
        if parent is None:
            out.append(node)
    return out


def _labelled(node: fb.Node) -> list[tuple[str, str, fb.Node]]:
    """(label, value, row) for every labelled table row under `node`, in the two shapes Meta
    writes: two cells (<td class=_a6_q>label<td class=_a6_r>value), or one cell that holds the
    label as its own text and the value in an element inside it."""
    out = []
    for tr in node.find_all("tr"):
        cells = tr.elements()
        if not cells or "_a6_q" not in cells[0].classes:
            continue
        if len(cells) == 2:
            out.append((cells[0].text().strip(), cells[1].text().strip(), tr))
        elif len(cells) == 1:
            label = " ".join("".join(c for c in cells[0].children if isinstance(c, str)).split())
            if label:
                out.append((label, "\n".join(e.text() for e in cells[0].elements()).strip(), tr))
    return out


def _record_ts(record: fb.Node, tz) -> int | None:
    """When a record happened: its <footer>, the `_a6-o` line that closes it, or the value
    cell of a row that holds a date."""
    footer = record.child("footer")
    if footer is not None and (ts := fb.parse_date(footer.text(), tz)) is not None:
        return ts
    for part in record.elements():
        if "_a6-o" in part.classes and (ts := fb.parse_date(part.text(), tz)) is not None:
            return ts
    for cell in record.find_all("td", "_a6_r"):
        if (ts := fb.parse_date(cell.text(), tz)) is not None:
            return ts
    return None


def _extract_html_user_entries(root: fb.Node | None, tz) -> list[tuple[str, int | None]]:
    """Extract `(username, ts)` pairs from an `_a6-g` HTML list page."""
    if root is None:
        return []
    out: list[tuple[str, int | None]] = []
    records = _records(root)
    if records:
        for sec in records:
            user = None
            # A row that names the account ("Username", "Media Owner") says it outright; a
            # heading inside a smaller record is a label ("Owner"), never the account.
            for lbl, val, row in _labelled(sec):
                if clean_key(lbl) in _ACCOUNT_ROW_KEYS:
                    href = next((a.attrs.get("href", "") for a in row.find_all("a")), "")
                    user = clean_username(val) or username_from_href(href)
                    if user:
                        break
            h2 = sec.child("h2")
            if not user and h2 is not None:
                user = clean_username(h2.text())
            if not user:
                for a in sec.find_all("a"):
                    user = username_from_href(a.attrs.get("href")) or clean_username(a.text())
                    if user:
                        break
            if not user and not sec.find_all("tr"):
                for line in sec.text().splitlines():
                    user = clean_username(line)
                    if user:
                        break
            if user:
                ts = _record_ts(sec, tz) or fb._footer_ts(sec, tz) or fb.parse_date(sec.text(), tz)
                out.append((user, ts))
        return out
    for a in root.find_all("a"):
        user = username_from_href(a.attrs.get("href")) or clean_username(a.text())
        if user:
            out.append((user, fb._footer_ts(a, tz)))
    return out


def parse_social(export: Export, owner_username: str = "",
                 unknown_keys: _KeyNames | None = None) -> tuple[list[tuple[str, int | None, str, str]], Counter]:
    """Parse all social signals across Layouts A, B, and C -> `(events, ignored_counts)`.
    Each event is `(kind, ts, username, direction)`."""
    events: list[tuple[str, int | None, str, str]] = []
    ignored: Counter = Counter()

    def _add(kind: str, ts: int | None, user: str | None, direction: str) -> None:
        if not user or user == owner_username:
            return
        events.append((kind, ts, user, direction))

    # 1. Layout A & C connection files
    for name in sorted(export.names):
        m = _CONN_FILE_RE.match(name)
        if not m:
            continue
        stem = m["stem"].lower()
        ext = m["ext"].lower()
        if stem not in _CONN_KIND_MAP:
            if unknown_keys is not None:
                unknown_keys.add(f"followers_and_following.{stem}")
            continue
        mapped = _CONN_KIND_MAP[stem]
        if ext == "json":
            data = export.read_json(name)
            pairs = _extract_string_list_entries(data, wrapper_domain="connections", unknown_keys=unknown_keys)
        else:
            pairs = _extract_html_user_entries(export.page(name), export.tz)
        if mapped is None:
            ignored[stem] += len(pairs)
            continue
        kind, direction = mapped
        for user, ts in pairs:
            _add(kind, ts, user, direction)

    # 2. Layout B legacy connections.json
    legacy_conn = export.read_json("connections.json")
    if isinstance(legacy_conn, dict):
        for top_key, mapping in legacy_conn.items():
            if top_key not in _LEGACY_CONN_MAP:
                if unknown_keys is not None:
                    unknown_keys.add(f"connections.json.{top_key}")
                continue
            target = _LEGACY_CONN_MAP[top_key]
            if not isinstance(mapping, dict):
                continue
            if target is None:
                ignored[top_key] += len(mapping)
                continue
            kind, direction = target
            for raw_user, raw_ts in mapping.items():
                user = clean_username(str(raw_user))
                if user:
                    _add(kind, _int_ts(raw_ts), user, direction)
                else:
                    ignored["malformed_entries"] += 1

    # 3. Likes (Layout A, B, C)
    for name in sorted(export.names):
        if _LIKES_JSON_RE.match(name):
            for user, ts in _extract_string_list_entries(export.read_json(name)):
                _add("like", ts, user, "out")
        elif _LIKES_HTML_RE.match(name):
            for user, ts in _extract_html_user_entries(export.page(name), export.tz):
                _add("like", ts, user, "out")

    legacy_likes = export.read_json("likes.json")
    if isinstance(legacy_likes, dict):
        for k, rows in legacy_likes.items():
            if k not in ("media_likes", "comment_likes") and unknown_keys is not None:
                unknown_keys.add(f"likes.json.{k}")
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, list) and len(row) >= 2:
                    _add("like", _int_ts(row[0]), clean_username(str(row[-1])), "out")

    # 4. Comments (Layout A, B, C)
    for name in sorted(export.names):
        if _COMMENTS_JSON_RE.match(name):
            payload = export.read_json(name)
            items = payload if isinstance(payload, list) else [
                x for v in (payload.values() if isinstance(payload, dict) else ())
                if isinstance(v, list) for x in v
            ]
            for item in items:
                if not isinstance(item, dict):
                    continue
                smap = item.get("string_map_data")
                if isinstance(smap, dict):
                    target_user = None
                    ts = None
                    for raw_k, v in smap.items():
                        ck = clean_key(raw_k)
                        if unknown_keys is not None and ck and ck not in _COMMENT_META_KEYS:
                            unknown_keys.add(f"comments.string_map_data.{raw_k}")
                        if not isinstance(v, dict):
                            continue
                        if v.get("timestamp"):
                            ts = ts or _int_ts(v.get("timestamp"))
                        if ck in _COMMENT_OWNER_KEYS:
                            target_user = clean_username(v.get("value")) or username_from_href(v.get("href"))
                    if target_user:
                        _add("comment", ts, target_user, "out")
                else:
                    for user, ts in _extract_string_list_entries([item]):
                        _add("comment", ts, user, "out")
        elif _COMMENTS_HTML_RE.match(name):
            root = export.page(name)
            for sec in _records(root):
                target_user = None
                for lbl, val, row in _labelled(sec):
                    ck = clean_key(lbl)
                    if ck in _COMMENT_OWNER_KEYS:
                        href = next((a.attrs.get("href", "") for a in row.find_all("a")), "")
                        target_user = clean_username(val) or username_from_href(href)
                        break
                if target_user:
                    _add("comment", _record_ts(sec, export.tz) or fb._footer_ts(sec, export.tz), target_user, "out")

    legacy_comments = export.read_json("comments.json")
    if isinstance(legacy_comments, dict):
        for k, rows in legacy_comments.items():
            if k not in ("media_comments", "live_comments") and unknown_keys is not None:
                unknown_keys.add(f"comments.json.{k}")
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, list) and len(row) >= 3:
                    _add("comment", _int_ts(row[0]), clean_username(str(row[2])), "out")

    # 5. Story interactions (Layout A, C)
    for name in sorted(export.names):
        if m := _STORY_JSON_RE.match(name):
            kind = "like" if "like" in m["stem"].lower() else "comment"
            for user, ts in _extract_string_list_entries(export.read_json(name)):
                _add(kind, ts, user, "out")
        elif m := _STORY_HTML_RE.match(name):
            kind = "like" if "like" in m["stem"].lower() else "comment"
            for user, ts in _extract_html_user_entries(export.page(name), export.tz):
                _add(kind, ts, user, "out")

    return events, ignored


# --- uploaded address book -------------------------------------------------------------

_CONTACT_FIRST_KEYS = frozenset({
    "first name", "nome", "primeiro nome", "nombre", "prenom", "vorname",
})
_CONTACT_LAST_KEYS = frozenset({
    "last name", "sobrenome", "apelido", "ultimo nome", "apellido", "apellidos",
    "cognome", "nom", "nachname",
})
_CONTACT_INFO_KEYS = frozenset({
    "contact information", "informacoes de contato", "informacao de contato",
    "informacoes de contacto", "informacao de contacto", "ponto de contato",
    "contact point", "contact", "informacion de contacto", "informazioni di contatto",
})
_CONTACT_IGNORE_KEYS = frozenset({
    "imported time", "time of first import", "hora da importacao", "data de importacao",
    "timestamp", "user_id",
})
_KNOWN_CONTACT_KEYS = _CONTACT_FIRST_KEYS | _CONTACT_LAST_KEYS | _CONTACT_INFO_KEYS | _CONTACT_IGNORE_KEYS


def _contact_value_identities(raw_val: str, region: str) -> list[tuple[str, str, str, str]]:
    """Parse an email or phone number from a contact field value; empty list if neither."""
    from .sources import _email

    val = fix_text(raw_val).strip()
    if not val:
        return []
    if em := _email(val):
        return [("email", em, "instagram", val)]
    if any(c.isdigit() for c in val) and not any(c.isalpha() for c in val):
        if ph := normalize_phone(val, region):
            return [("phone", ph, "instagram", val)]
    return []


def _parse_contact_field_pairs(
    pairs: list[tuple[str, str, bool]],
    region: str,
    unknown_keys: _KeyNames | None = None,
) -> tuple[str, str, str, list[tuple[str, str, str, str]]]:
    """Resolve `(full_name, given, family, identities)` from `(key, value, has_timestamp)` pairs.

    Accepts Portuguese, English, Spanish, Italian, French, and German labels directly, and
    falls back to value shape (email/phone vs text) and positional order when the account
    language uses unknown keys.
    """
    first_parts: list[str] = []
    last_parts: list[str] = []
    unknown_name_parts: list[str] = []
    identities: list[tuple[str, str, str, str]] = []

    for raw_k, raw_v, has_ts in pairs:
        ck = clean_key(raw_k)
        val = " ".join(fix_text(raw_v).split())
        if ck in _CONTACT_IGNORE_KEYS:
            continue
        if ck in _CONTACT_FIRST_KEYS:
            if val:
                first_parts.append(val)
            continue
        if ck in _CONTACT_LAST_KEYS:
            if val:
                last_parts.append(val)
            continue
        if ck in _CONTACT_INFO_KEYS:
            identities.extend(_contact_value_identities(val, region))
            continue

        # Unknown language key: record the Meta schema key name, then classify by shape/position.
        if unknown_keys is not None and raw_k:
            unknown_keys.add(f"synced_contacts.{raw_k}")
        if not val and has_ts:
            continue
        found = _contact_value_identities(val, region)
        if found:
            identities.extend(found)
        elif val:
            unknown_name_parts.append(val)

    given = first_parts[0] if first_parts else (unknown_name_parts[0] if unknown_name_parts else "")
    family = last_parts[0] if last_parts else (
        " ".join(unknown_name_parts[1:]) if not first_parts and len(unknown_name_parts) > 1
        else (unknown_name_parts[0] if first_parts and unknown_name_parts else "")
    )
    full_name = " ".join(x for x in (given, family) if x)
    # Deduplicate identities while preserving order.
    dedup = list({(k, v): (k, v, t, r) for k, v, t, r in identities}.values())
    return full_name, given, family, dedup


def parse_uploaded_contacts(
    export: Export,
    region: str,
    unknown_keys: _KeyNames | None = None,
) -> tuple[list[dict], int]:
    """Parse uploaded contacts across Layouts A, B, and C -> `(entries, skipped_without_contact)`."""
    entries: list[dict] = []
    skipped = 0
    seen: set[tuple[str, tuple[tuple[str, str], ...]]] = set()

    def _record(full_name: str, given: str, family: str, idents: list[tuple[str, str, str, str]]) -> None:
        nonlocal skipped
        if not idents:
            skipped += 1
            return
        sig = (fb.fb_key(full_name), tuple(sorted((k, v) for k, v, *_ in idents)))
        if sig in seen:
            return
        seen.add(sig)
        entries.append({"name": full_name, "given": given, "family": family, "identities": idents})

    # 1. Layout A synced_contacts.json
    for cpath in _CONTACTS_JSON_PATHS:
        data = export.read_json(cpath)
        if data is None:
            continue
        rows = data if isinstance(data, list) else (
            data.get("contacts_contact_info") if isinstance(data, dict) else None
        )
        if isinstance(data, dict) and rows is None:
            rows = [x for v in data.values() if isinstance(v, list) for x in v]
        for item in rows or ():
            if not isinstance(item, dict):
                continue
            smap = item.get("string_map_data")
            if isinstance(smap, dict):
                pairs = [
                    (str(k), str(v.get("value") or ""), bool(v.get("timestamp")))
                    for k, v in smap.items()
                    if isinstance(v, dict)
                ]
                _record(*_parse_contact_field_pairs(pairs, region, unknown_keys))

    # 2. Layout B legacy contacts.json
    legacy = export.read_json("contacts.json")
    if isinstance(legacy, list):
        for item in legacy:
            if not isinstance(item, dict):
                continue
            pairs = [(str(k), str(v or ""), False) for k, v in item.items() if not isinstance(v, (dict, list))]
            _record(*_parse_contact_field_pairs(pairs, region, unknown_keys))

    # 3. Layout C synced_contacts.html
    for hpath in _CONTACTS_HTML_PATHS:
        root = export.page(hpath)
        for table in root.find_all("table") if root else []:
            if table.find_all("table")[1:]:
                continue
            pairs = [(lbl, val, False) for lbl, val, _row in _labelled(table)]
            if pairs:
                _record(*_parse_contact_field_pairs(pairs, region, unknown_keys))

    return entries, skipped


# --- direct and group messages ---------------------------------------------------------

# Instagram DM reaction and bookkeeping notices written as `content` in JSON / HTML exports.
_IG_REACTION_RE = re.compile(
    r"^(?:"
    r"(?:(?:você|you)\s+)?(?:curtiu|liked|unliked|não curtiu mais)\s+(?:uma|a)\s+(?:mensagem|message)"
    r"|(?:(?:você|you)\s+)?(?:reagiu(?:\s+com)?|reacted)\s+\S{1,20}\s+(?:à sua|a uma|na sua|to your|to a)\s+(?:mensagem|message)"
    r"|(?:(?:você|you)\s+)?(?:removeu a reação|removed\s+\S{1,20}\s+reaction)\b.{0,40}"
    r")\.?$",
    re.I,
)
_IG_CALL_START_RE = re.compile(
    r"^(?:você|you|.{1,80})\s+(?:iniciou uma (?:chamada|ligação|conversa) de (?:vídeo|áudio|voz)"
    r"|started an? (?:video chat|video call|audio call|voice call))\.?$",
    re.I,
)
_IG_CALL_END_RE = re.compile(
    r"^(?:(?:a|the)\s+)?(?:(?:chamada|ligação|conversa) de (?:vídeo|áudio|voz)|video chat|video call|audio call|voice call)"
    r"\s+(?:terminou|ended)\.?$",
    re.I,
)
_IG_MISSED_CALL_RE = re.compile(
    r"^(?:(?:você|you)\s+)?(?:perdeu uma (?:chamada|ligação|conversa)(?: de (?:vídeo|áudio|voz))?"
    r"|missed an? (?:video chat|video call|audio call|voice call|call)).*\.?$",
    re.I,
)
_IG_SENT_MEDIA_RE = re.compile(
    r"^(?:.{1,80}\s+)?(?:enviou (?:um|uma) (?:anexo|foto|vídeo|áudio|reel|publicação|post|story|figurinha|gif|link)"
    r"|compartilhou (?:um|uma) (?:story|reel|publicação|post)"
    r"|sent an? (?:attachment|photo|video|audio|voice message|reel|post|story|sticker|gif|link)"
    r"|shared an? (?:story|reel|post))\.?$",
    re.I,
)
_IG_GROUP_SYSTEM_RE = re.compile(
    r"^.{1,80}\s+(?:criou o grupo|created the group"
    r"|deu o nome de .{1,120} ao grupo|mudou o nome do grupo para .{1,120}|changed the group name to .{1,120}"
    r"|alterou o tema(?: da conversa)?.*|changed the theme.*"
    r")\.?$",
    re.I,
)

_KNOWN_JSON_MSG_KEYS = frozenset({
    "sender_name", "timestamp_ms", "content", "type", "is_unsent", "is_geoblocked_for_viewer",
    "is_unsent_image_by_messenger_kid_parent", "photos", "videos", "audio_files", "gifs",
    "files", "sticker", "share", "reactions", "call_duration", "users", "ip",
})
_KNOWN_LEGACY_MSG_KEYS = frozenset({
    "sender", "created_at", "text", "media", "media_owner", "media_share_caption",
    "media_share_url", "story_share", "animated_media_images", "voice_media",
    "video_call_action", "likes", "heart", "link",
})


_IG_SENT_VOICE_RE = re.compile(
    r"^(?:.{1,80}\s+)?(?:enviou (?:um|uma) (?:áudio|mensagem de voz)|sent an? (?:audio|voice (?:message|clip)))\.?$",
    re.I,
)


def _classify_json_message_with_voice(
    m: dict, unknown_keys: _KeyNames | None = None
) -> tuple[str, str | None, int, int, str | None] | None:
    """Classify one Layout A JSON message -> `(kind, text, n_att, n_reactions, voice_uri)` or `None`."""
    if unknown_keys is not None:
        for k in m:
            if k not in _KNOWN_JSON_MSG_KEYS:
                unknown_keys.add(f"messages.{k}")

    n_reactions = len(m.get("reactions") or ()) if isinstance(m.get("reactions"), list) else 0
    if m.get("is_unsent"):
        return "deleted", None, 0, n_reactions, None

    text = fix_text(m.get("content") or "").strip()
    share = m.get("share") if isinstance(m.get("share"), dict) else {}
    share_link = fix_text(share.get("link") or "").strip() or None
    audio_list = m.get("audio_files") if isinstance(m.get("audio_files"), list) else []
    voice_uri = next(
        (
            str(a.get("uri")).strip()
            for a in audio_list
            if isinstance(a, dict) and isinstance(a.get("uri"), str) and a.get("uri").strip()
        ),
        None,
    )
    n_att = sum(
        len(m.get(k) or ())
        for k in ("photos", "videos", "audio_files", "gifs", "files")
        if isinstance(m.get(k), list)
    )
    has_sticker = bool(m.get("sticker"))

    if "call_duration" in m and m.get("call_duration") is not None:
        try:
            dur = int(m.get("call_duration") or 0)
        except (TypeError, ValueError):
            dur = 0
        if dur > 0 and not (text and (_IG_MISSED_CALL_RE.match(text) or fb._MISSED.match(text))):
            return "call", None, 0, n_reactions, None
        return "other", None, 0, n_reactions, None

    if text and len(text) < 300:
        if _IG_REACTION_RE.match(text) or fb._SYSTEM.match(text) or _IG_GROUP_SYSTEM_RE.match(text):
            return None
        if _IG_CALL_START_RE.match(text):
            return None
        if _IG_MISSED_CALL_RE.match(text) or fb._MISSED.match(text):
            return "other", None, 0, n_reactions, None
        if _IG_CALL_END_RE.match(text) or fb._CALL.match(text):
            return "call", None, 0, n_reactions, None
        if _IG_SENT_MEDIA_RE.match(text) or fb._SENT.match(text):
            if audio_list or voice_uri is not None or (
                n_att == 0 and not share_link and not has_sticker and (_IG_SENT_VOICE_RE.match(text) or fb._SENT_VOICE.match(text))
            ):
                return "voice", None, max(n_att, 1), n_reactions, voice_uri
            return "media", share_link, max(n_att, 1), n_reactions, None

    if text:
        return "text", text, n_att, n_reactions, None
    if has_sticker:
        return "sticker", None, max(n_att, 1), n_reactions, None
    if audio_list or voice_uri is not None:
        return "voice", None, max(n_att, 1), n_reactions, voice_uri
    if n_att:
        return "media", None, n_att, n_reactions, None
    if share_link:
        return "media", share_link, 1, n_reactions, None
    return "other", None, 0, n_reactions, None


def _classify_json_message(m: dict, unknown_keys: _KeyNames | None = None) -> tuple[str, str | None, int, int] | None:
    """Classify one Layout A JSON message object -> `(kind, text, n_att, n_reactions)` or `None`."""
    res = _classify_json_message_with_voice(m, unknown_keys)
    return res[:4] if res is not None else None


def _classify_legacy_message_with_voice(
    m: dict, unknown_keys: _KeyNames | None = None
) -> tuple[str, str | None, int, int, str | None] | None:
    """Classify one Layout B (`messages.json`) message -> `(kind, text, n_att, n_reactions, voice_uri)` or `None`."""
    if unknown_keys is not None:
        for k in m:
            if k not in _KNOWN_LEGACY_MSG_KEYS:
                unknown_keys.add(f"messages.json.{k}")

    n_reactions = len(m.get("likes") or ()) if isinstance(m.get("likes"), list) else (1 if m.get("heart") else 0)
    if isinstance(m.get("video_call_action"), dict) or m.get("video_call_action"):
        vca = m.get("video_call_action")
        dur = vca.get("duration", 1) if isinstance(vca, dict) else 1
        action_txt = str(vca.get("action") or "").lower() if isinstance(vca, dict) else ""
        if "missed" in action_txt or dur == 0:
            return "other", None, 0, n_reactions, None
        return "call", None, 0, n_reactions, None

    text = fix_text(m.get("text") or "").strip()
    raw_voice = m.get("voice_media")
    voice_uri = None
    if isinstance(raw_voice, str) and raw_voice.strip() and not raw_voice.strip().startswith(("http://", "https://")):
        voice_uri = raw_voice.strip()
    elif isinstance(raw_voice, dict) and isinstance(raw_voice.get("uri"), str):
        voice_uri = raw_voice["uri"].strip() or None
    share_url = fix_text(m.get("media_share_url") or m.get("media") or m.get("link") or "").strip() or None
    has_anim = bool(m.get("animated_media_images"))
    has_media = bool(m.get("media") or m.get("media_share_url") or raw_voice)

    if text and len(text) < 300:
        if _IG_REACTION_RE.match(text) or fb._SYSTEM.match(text) or _IG_GROUP_SYSTEM_RE.match(text):
            return None
        if _IG_CALL_START_RE.match(text):
            return None
        if _IG_MISSED_CALL_RE.match(text) or fb._MISSED.match(text):
            return "other", None, 0, n_reactions, None
        if _IG_CALL_END_RE.match(text) or fb._CALL.match(text):
            return "call", None, 0, n_reactions, None

    if text:
        return "text", text, int(has_media), n_reactions, None
    if has_anim:
        return "sticker", None, 1, n_reactions, None
    if raw_voice:
        return "voice", None, 1, n_reactions, voice_uri
    if has_media or share_url or m.get("story_share"):
        return "media", (share_url if share_url and share_url.startswith(("http://", "https://")) else None), 1, n_reactions, None
    return "other", None, 0, n_reactions, None


def _classify_legacy_message(m: dict, unknown_keys: _KeyNames | None = None) -> tuple[str, str | None, int, int] | None:
    """Classify one Layout B (`messages.json`) message object -> `(kind, text, n_att, n_reactions)` or `None`."""
    res = _classify_legacy_message_with_voice(m, unknown_keys)
    return res[:4] if res is not None else None


def _participant_keys(raw_name: str) -> set[str]:
    """Normalized keys by which a participant string might match the archive owner."""
    out: set[str] = set()
    cleaned = fix_text(raw_name).strip()
    if not cleaned or is_placeholder(cleaned):
        return out
    if fk := fb.fb_key(cleaned):
        out.add(fk)
    if u := clean_username(cleaned):
        out.add(u)
    return out


def _infer_owner_keys_from_raw_threads(raw_threads: list[dict]) -> set[str]:
    """Fallback owner detection when the profile file is missing (mirrors `whatsapp_export.resolve_owner`)."""
    per_thread: list[set[str]] = []
    for t in raw_threads:
        keys: set[str] = set()
        for p in t["participants"]:
            keys |= _participant_keys(p)
        for _ts, sender, *_ in t["raw_messages"]:
            keys |= _participant_keys(sender)
        if keys:
            per_thread.append(keys)

    if len(per_thread) >= 2:
        common = set(per_thread[0]).intersection(*per_thread[1:])
        if len(common) == 1:
            return common

    inferred: set[str] = set()
    for t in raw_threads:
        p_list = [p for p in t["participants"] if not is_placeholder(p)]
        if len(p_list) != 2:
            continue
        t_keys = _participant_keys(t.get("title") or "")
        if not t_keys:
            continue
        k0, k1 = _participant_keys(p_list[0]), _participant_keys(p_list[1])
        if k0 & t_keys and not (k1 & t_keys):
            inferred |= k1
        elif k1 & t_keys and not (k0 & t_keys):
            inferred |= k0
    if len(inferred) == 1:
        return inferred
    return set()


def _folder_slug(ext_id: str) -> str:
    """Extract `<slug>` from `inbox/<slug>_<numeric_id>` (or `inbox/<slug>`)."""
    folder = ext_id.rsplit("/", 1)[-1]
    m = re.match(r"^(.+?)_(\d+)$", folder)
    return (m.group(1) if m else folder).lower()


def _resolve_participant(
    raw_name: str,
    *,
    by_handle: bool,
    is_group: bool,
    ext_id: str,
    known_users: set[str],
    owner_username: str,
) -> tuple[str, str, str]:
    """Map a non-owner DM participant to `(identity_value, display_name, handle)`.

    - Returns `(username, display_name, username)` when linked unambiguously to an `@username`;
    - Returns `("name:" + fb_key(display_name), display_name, "")` when only a display name is known.
    """
    cleaned = " ".join(fix_text(raw_name).split())
    if by_handle:
        u = clean_username(cleaned)
        if u:
            return u, "", u

    # 1. Display name itself is a known @username in this archive.
    as_user = clean_username(cleaned)
    if as_user and as_user in known_users and as_user != owner_username:
        return as_user, "", as_user

    # 2. One-to-one thread folder `<slug>_<id>` brings the partner's @username.
    if not is_group and ext_id:
        slug = clean_username(_folder_slug(ext_id))
        if slug and slug != owner_username:
            if slug in known_users:
                disp = "" if (as_user == slug) else cleaned
                return slug, disp, slug
            if as_user == slug:
                return slug, "", slug
            # Meta's display-name folder slugifier strips spaces and punctuation (`[a-z0-9]+`),
            # never inserting `.` or `_`. Handle punctuation in `<slug>` absent from `cleaned`
            # comes directly from the partner's `@username`.
            if ("." in slug or "_" in slug) and ("." not in cleaned and "_" not in cleaned):
                return slug, cleaned, slug

    # 3. Display name only (same strategy as Facebook; `people.py` handles name matching).
    return f"name:{fb.fb_key(cleaned)}", cleaned, ""


def parse_raw_threads(
    export: Export,
    unknown_keys: _KeyNames | None = None,
    *,
    store_voice_dir: Path | None = None,
) -> tuple[list[dict], Counter]:
    """Read raw threads from Layout A (JSON), Layout B (`messages.json`), and Layout C (HTML)."""
    raw_threads: list[dict] = []
    counts: Counter = Counter()

    def _resolve_vmeta(kind: str, v_uri: str | None, page_cpath: str | None) -> tuple | None:
        if kind != "voice":
            return None
        if store_voice_dir is not None and v_uri:
            stored = export.store_voice_uri(v_uri, page_cpath, store_voice_dir)
            if stored is not None:
                return (*stored, None)
        return (None, None, None, None, None)

    # 1. Layout A JSON threads
    json_files: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for name in export.names:
        if m := _MSG_JSON_RE.match(name):
            json_files[m["thread"]].append((int(m["n"]), name))

    for ext_id, pages in sorted(json_files.items()):
        title = ""
        participants: list[str] = []
        seen_p: set[str] = set()
        raw_msgs: list[tuple] = []
        seen_msg_keys: set[tuple] = set()
        for _n, fname in sorted(pages):
            data = export.read_json(fname)
            if not isinstance(data, dict):
                continue
            if not title and data.get("title"):
                title = fix_text(str(data["title"])).strip()
            for p in data.get("participants") or ():
                pname = fix_text(str(p.get("name") if isinstance(p, dict) else p or "")).strip()
                if pname and pname not in seen_p:
                    seen_p.add(pname)
                    participants.append(pname)
            page_msgs = data.get("messages") or ()
            # Meta orders messages newest-first within each `message_N.json`.
            for m_obj in reversed(page_msgs) if isinstance(page_msgs, list) else ():
                if not isinstance(m_obj, dict):
                    continue
                classified = _classify_json_message_with_voice(m_obj, unknown_keys)
                if classified is None:
                    counts["system_notices"] += 1
                    continue
                kind, text, n_att, n_react, v_uri = classified
                sender = fix_text(str(m_obj.get("sender_name") or "")).strip()
                ts = _ms_ts(m_obj.get("timestamp_ms"))
                dedup_k = (ts, fb.fb_key(sender), kind, text or "", n_att, v_uri or "")
                if dedup_k in seen_msg_keys:
                    continue
                seen_msg_keys.add(dedup_k)
                vmeta = _resolve_vmeta(kind, v_uri, fname)
                raw_msgs.append((ts, sender, kind, text, n_att, n_react, vmeta))
        raw_msgs.sort(key=lambda r: (r[0] is None, r[0] or 0))
        raw_threads.append({
            "ext_id": ext_id,
            "title": title,
            "participants": participants,
            "is_group_hint": False,
            "by_handle": False,
            "raw_messages": raw_msgs,
        })

    # 2. Layout B legacy `messages.json` (participants & senders are already @usernames)
    legacy_msgs = export.read_json("messages.json")
    if isinstance(legacy_msgs, list):
        by_legacy_key: dict[str, dict] = {}
        for idx, conv in enumerate(legacy_msgs):
            if not isinstance(conv, dict):
                continue
            parts = [
                u for raw_p in (conv.get("participants") or ())
                if (u := clean_username(str(raw_p))) is not None
            ]
            items = conv.get("conversation") or ()
            raw_msgs = []
            for m_obj in reversed(items) if isinstance(items, list) else ():
                if not isinstance(m_obj, dict):
                    continue
                classified = _classify_legacy_message_with_voice(m_obj, unknown_keys)
                if classified is None:
                    counts["system_notices"] += 1
                    continue
                kind, text, n_att, n_react, v_uri = classified
                sender = clean_username(str(m_obj.get("sender") or "")) or fix_text(str(m_obj.get("sender") or "")).strip()
                ts = _iso_ts(str(m_obj.get("created_at") or ""))
                vmeta = _resolve_vmeta(kind, v_uri, "messages.json")
                raw_msgs.append((ts, sender, kind, text, n_att, n_react, vmeta))
            sig = ",".join(sorted(set(parts))) or f"unnamed-{idx}"
            slot = by_legacy_key.get(sig)
            if slot is None:
                by_legacy_key[sig] = {
                    "ext_id": f"legacy:{sig}",
                    "title": fix_text(str(conv.get("title") or "")).strip(),
                    "participants": list(dict.fromkeys(parts)),
                    "is_group_hint": len(set(parts)) > 2,
                    "by_handle": True,
                    "raw_messages": raw_msgs,
                }
            else:
                existing_seen = {(rm[0], rm[1], rm[2], rm[3] or "", rm[4]) for rm in slot["raw_messages"]}
                for rm in raw_msgs:
                    dk = (rm[0], rm[1], rm[2], rm[3] or "", rm[4])
                    if dk not in existing_seen:
                        existing_seen.add(dk)
                        slot["raw_messages"].append(rm)
        for slot in by_legacy_key.values():
            slot["raw_messages"].sort(key=lambda r: (r[0] is None, r[0] or 0))
            raw_threads.append(slot)

    # 3. Layout C HTML threads (only threads not already read from JSON)
    html_files: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for name in export.names:
        if m := _MSG_HTML_RE.match(name):
            if m["thread"] not in json_files:
                html_files[m["thread"]].append((int(m["n"]), name))

    for ext_id, pages in sorted(html_files.items()):
        title = ""
        participants: list[str] = []
        is_group_hint = False
        sections: list[tuple[str, fb.Node]] = []
        for _n, fname in sorted(pages):
            root = export.page(fname)
            if root is None:
                continue
            if not title and (h1 := root.find_all("h1")):
                title = h1[0].text().strip()
            for sec in _records(root):
                h2 = sec.child("h2")
                if h2 is None:
                    continue
                if "_a6-i" in h2.classes:
                    sections.append((fname, sec))
                    continue
                line = h2.text().strip()
                if line.startswith(("Participantes:", "Participants:")):
                    participants = fb._participants(line)
                    is_group_hint = True
                elif line.startswith(("Link de convite do grupo", "Link do convite do grupo", "Group invite link",
                                      "Group invitation link")):
                    is_group_hint = True
        if title.startswith(("Participantes:", "Participants:")):
            participants = participants or fb._participants(title)
            title = ""
        raw_msgs = []
        seen_html_keys: set[tuple] = set()
        for page_fname, sec in reversed(sections):
            sender = sec.child("h2").text().strip()
            parsed = fb._message_with_voice(sec)
            if parsed is None:
                counts["system_notices"] += 1
                continue
            kind, text, n_att, v_uri = parsed
            if kind == "text" and text and len(text) < 300:
                if _IG_REACTION_RE.match(text) or _IG_CALL_START_RE.match(text) or _IG_GROUP_SYSTEM_RE.match(text):
                    counts["system_notices"] += 1
                    continue
                if _IG_MISSED_CALL_RE.match(text):
                    kind, text, n_att, v_uri = "other", None, 0, None
                elif _IG_CALL_END_RE.match(text):
                    kind, text, n_att, v_uri = "call", None, 0, None
                elif _IG_SENT_MEDIA_RE.match(text):
                    if v_uri is not None or (n_att == 0 and (_IG_SENT_VOICE_RE.match(text) or fb._SENT_VOICE.match(text))):
                        kind, text, n_att = "voice", None, max(n_att, 1)
                    else:
                        kind, text, n_att, v_uri = "media", None, max(n_att, 1), None
            ts = _record_ts(sec, export.tz) or fb._footer_ts(sec, export.tz)
            dk = (ts, fb.fb_key(sender), kind, text or "", n_att, v_uri or "")
            if dk in seen_html_keys:
                continue
            seen_html_keys.add(dk)
            vmeta = _resolve_vmeta(kind, v_uri, page_fname)
            raw_msgs.append((ts, sender, kind, text, n_att, 0, vmeta))
        raw_msgs.sort(key=lambda r: (r[0] is None, r[0] or 0))
        raw_threads.append({
            "ext_id": ext_id,
            "title": title,
            "participants": participants,
            "is_group_hint": is_group_hint,
            "by_handle": False,
            "raw_messages": raw_msgs,
        })

    return raw_threads, counts


def build_threads(
    raw_threads: list[dict],
    *,
    owner_keys: set[str],
    owner_username: str,
    known_users: set[str],
    counts: Counter,
) -> tuple[list[dict], dict[str, tuple[str, str]]]:
    """Resolve owner (`from_me`) and participant identities on `raw_threads`.

    Returns `(threads, participant_cards)` where `participant_cards` maps
    `identity_value -> (display_name, handle)`.
    """
    def is_owner(raw_name: str) -> bool:
        keys = _participant_keys(raw_name)
        return bool(keys and (keys & owner_keys))

    def is_other_person(raw_name: str) -> bool:
        return bool(raw_name and not is_placeholder(raw_name) and not is_owner(raw_name))

    threads: list[dict] = []
    participant_cards: dict[str, tuple[str, str]] = {}

    def _register_member(raw_name: str, *, by_handle: bool, is_group: bool, ext_id: str) -> str:
        ival, disp, handle = _resolve_participant(
            raw_name,
            by_handle=by_handle,
            is_group=is_group,
            ext_id=ext_id,
            known_users=known_users,
            owner_username=owner_username,
        )
        prev_disp, prev_handle = participant_cards.get(ival, ("", ""))
        best_disp = prev_disp or disp
        best_handle = prev_handle or handle
        participant_cards[ival] = (best_disp, best_handle)
        return ival

    for rt in raw_threads:
        by_handle = rt["by_handle"]
        ext_id = rt["ext_id"]
        listed_others = [p for p in rt["participants"] if is_other_person(p)]
        sender_others = [
            s for _ts, s, *_ in rt["raw_messages"]
            if is_other_person(s)
        ]
        # Distinct non-owner participants by normalized key.
        distinct_others: dict[str, str] = {}
        for p in [*listed_others, *sender_others]:
            pk = clean_username(p) if by_handle else fb.fb_key(p)
            if pk:
                distinct_others.setdefault(pk, p)

        title = rt["title"]
        is_group = bool(rt["is_group_hint"] or len(distinct_others) > 1)

        if is_group:
            member_names = list(distinct_others.values())
            member_vals = [
                _register_member(n, by_handle=by_handle, is_group=True, ext_id=ext_id)
                for n in member_names
            ]
            name_to_val = {
                (clean_username(n) if by_handle else fb.fb_key(n)): val
                for n, val in zip(member_names, member_vals)
            }
            if by_handle and ext_id.startswith("legacy:"):
                ext_id = f"group:{','.join(sorted(dict.fromkeys(member_vals)))}"
            msgs = []
            voice_media: dict[int, tuple] = {}
            for ts, sender, kind, text, n_att, n_react, *rest in rt["raw_messages"]:
                mine = int(is_owner(sender))
                s_val = None
                if not mine and is_other_person(sender):
                    sk = clean_username(sender) if by_handle else fb.fb_key(sender)
                    s_val = name_to_val.get(sk)
                if kind == "voice":
                    voice_media[len(msgs)] = rest[0] if rest and rest[0] is not None else (None, None, None, None, None)
                msgs.append((ts, s_val, mine, kind, text, n_att, n_react))
            threads.append({
                "ext_id": ext_id,
                "title": title or None,
                "is_group": 1,
                "members": list(dict.fromkeys(member_vals)),
                "messages": msgs,
                "voice_media": voice_media,
            })
        else:
            partner_name = (
                next(iter(distinct_others.values()))
                if len(distinct_others) == 1
                else (title if is_other_person(title) else None)
            )
            if partner_name is None:
                counts["skipped_threads"] += 1
                continue
            partner_val = _register_member(partner_name, by_handle=by_handle, is_group=False, ext_id=ext_id)
            if by_handle and ext_id.startswith("legacy:"):
                ext_id = f"dm:{partner_val}"
            msgs = []
            voice_media = {}
            for ts, sender, kind, text, n_att, n_react, *rest in rt["raw_messages"]:
                mine = int(is_owner(sender))
                if kind == "voice":
                    voice_media[len(msgs)] = rest[0] if rest and rest[0] is not None else (None, None, None, None, None)
                msgs.append((ts, None if mine else partner_val, mine, kind, text, n_att, n_react))
            threads.append({
                "ext_id": ext_id,
                "title": None,
                "is_group": 0,
                "members": [partner_val],
                "messages": msgs,
                "voice_media": voice_media,
            })

    return threads, participant_cards


# --- full parse & read-only measurement ------------------------------------------------


class _KeyNames(dict):
    """Key names the parser did not know, with how many times each one was met."""

    def add(self, name: str) -> None:
        self[name] = self.get(name, 0) + 1


# Where an unknown key name can come from: the text before the name itself, longest first.
# `True` = one object per archive (a profile, the top of one file): the name is met once by
# nature. `False` = one object per entry (a message, a contact): a real key name comes back.
_KEY_DOMAINS = (
    ("profile.string_map_data.", True), ("comments.string_map_data.", False), ("connections.json.", True),
    ("messages.json.", False), ("likes.json.", True), ("comments.json.", True),
    ("followers_and_following.", True), ("synced_contacts.", False), ("connections.", True),
    ("messages.", False),
)
_MAX_NAMES_PER_DOMAIN = 12
_LABEL_CHARS_RE = re.compile(r"[^\W\d]|[ _.'()-]|\d", re.UNICODE)


def _shown_key_names(found: _KeyNames) -> tuple[list[str], int]:
    """`(names to show, how many were hidden)`.

    A key name is Meta's own word and safe to print; a personal value used as a key (an account
    name, a phone number, an address) is not, and a changed file shape could put one there.
    A name is shown only when all of this holds:

    - it reads like a label: letters, spaces and a little punctuation, no `@`, `/` or `:`, no
      run of four digits, up to 80 characters;
    - it comes back in more than one entry, where entries repeat (messages, contacts, comments):
      a map keyed by people has each key once;
    - its place has few unknown names: more than a dozen is a map keyed by values, not a schema.
    """
    by_domain: dict[str, list[tuple[str, int]]] = defaultdict(list)
    once: dict[str, bool] = {}
    for name, times in found.items():
        domain, single = next(((d, one) for d, one in _KEY_DOMAINS if name.startswith(d)), ("", False))
        by_domain[domain].append((name, times))
        once[domain] = single
    shown: list[str] = []
    hidden = 0
    for domain, names in by_domain.items():
        crowded = len(names) > _MAX_NAMES_PER_DOMAIN
        for name, times in names:
            label_like = (
                0 < len(name) <= 80
                and all(_LABEL_CHARS_RE.fullmatch(ch) for ch in name)
                and not re.search(r"\d{4}", name)
            )
            if label_like and not crowded and (times > 1 or once[domain]):
                shown.append(name)
            else:
                hidden += 1
    return sorted(shown), hidden


def parse_export(
    export: Export, region: str = "BR", *, store_voice_dir: Path | None = None
) -> dict:
    """Parse an `Export` completely into memory without touching SQLite."""
    unknown_keys = _KeyNames()
    profile = parse_owner_profile(export, unknown_keys)
    owner_username = profile["username"]
    owner_name = profile["name"]

    events, ignored_social = parse_social(export, owner_username=owner_username, unknown_keys=unknown_keys)
    uploaded, skipped_contacts = parse_uploaded_contacts(export, region, unknown_keys=unknown_keys)
    raw_threads, msg_counts = parse_raw_threads(
        export, unknown_keys=unknown_keys, store_voice_dir=store_voice_dir
    )

    owner_keys: set[str] = set()
    if owner_username:
        owner_keys.add(owner_username)
        owner_keys.add(fb.fb_key(owner_username))
    if owner_name:
        owner_keys.add(fb.fb_key(owner_name))
    owner_inferred = False
    if not owner_keys and raw_threads:
        owner_keys = _infer_owner_keys_from_raw_threads(raw_threads)
        owner_inferred = bool(owner_keys)

    # Known @usernames from connections and social activity (never from display names).
    known_users = {user for _kind, _ts, user, _dir in events if user != owner_username}

    threads: list[dict] = []
    participant_cards: dict[str, tuple[str, str]] = {}
    if not raw_threads or owner_keys:
        threads, participant_cards = build_threads(
            raw_threads,
            owner_keys=owner_keys,
            owner_username=owner_username,
            known_users=known_users,
            counts=msg_counts,
        )

    return {
        "layouts": export.layouts,
        "zips_read": len(export.zips),
        "zips_skipped": export.skipped,
        "profile": profile,
        "owner_keys": owner_keys,
        "owner_inferred": owner_inferred,
        "raw_threads_count": len(raw_threads),
        "threads": threads,
        "participant_cards": participant_cards,
        "events": events,
        "uploaded": uploaded,
        "ignored": {
            "system_notices": msg_counts["system_notices"],
            "skipped_threads": msg_counts["skipped_threads"],
            "contacts_without_email_or_phone": skipped_contacts,
            **dict(ignored_social),
        },
        "unknown_keys": _shown_key_names(unknown_keys)[0],
        "unknown_keys_hidden": _shown_key_names(unknown_keys)[1],
        "media_only": export.media_only,
    }


def measure_archive(target: Path | list[Path] | None = None, *, region: str = "BR") -> dict:
    """Read-only measurement of one or more Instagram export `.zip` files (aggregate counts
    and Meta schema key names only; never personal values)."""
    if target is None:
        zip_paths = find_export()
    elif isinstance(target, Path):
        zip_paths = find_export(target) if target.is_dir() else [target]
    else:
        zip_paths = list(target)
    if not zip_paths:
        return {"found": False, "zips_read": 0}

    with Export(zip_paths) as export:
        parsed = parse_export(export, region=region)

    strong_users = {u for kind, _ts, u, _d in parsed["events"] if kind in STRONG_SOCIAL_KINDS}
    dm_handles = {v for v in parsed["participant_cards"] if not v.startswith("name:")}
    dm_names_only = {v for v in parsed["participant_cards"] if v.startswith("name:")}
    carded_users = strong_users | dm_handles

    by_signal: Counter = Counter()
    seen_ev: set[tuple] = set()
    unrecorded = 0
    for kind, ts, user, direction in parsed["events"]:
        ev_k = (kind, ts, user, direction)
        if ev_k in seen_ev:
            continue
        seen_ev.add(ev_k)
        if kind in WEAK_SOCIAL_KINDS and user not in carded_users:
            unrecorded += 1
            continue
        by_signal[f"{kind}/{direction}"] += 1

    followers = {u for k, _ts, u, _d in parsed["events"] if k == "follower"}
    following = {u for k, _ts, u, _d in parsed["events"] if k == "follow"}
    close_friends = {u for k, _ts, u, _d in parsed["events"] if k == "close_friend"}
    blocked = {u for k, _ts, u, _d in parsed["events"] if k == "block"}

    n_direct = sum(1 for t in parsed["threads"] if not t["is_group"])
    n_groups = sum(1 for t in parsed["threads"] if t["is_group"])
    n_mine = sum(m[2] for t in parsed["threads"] for m in t["messages"])
    n_total_msgs = sum(len(t["messages"]) for t in parsed["threads"])
    n_calls = sum(1 for t in parsed["threads"] for m in t["messages"] if m[3] == "call")
    n_voice = sum(1 for t in parsed["threads"] for m in t["messages"] if m[3] == "voice")
    n_media = sum(1 for t in parsed["threads"] for m in t["messages"] if m[3] in ("media", "sticker"))
    n_deleted = sum(1 for t in parsed["threads"] for m in t["messages"] if m[3] == "deleted")

    n_up_email = sum(1 for c in parsed["uploaded"] if any(k == "email" for k, *_ in c["identities"]))
    n_up_phone = sum(1 for c in parsed["uploaded"] if any(k == "phone" for k, *_ in c["identities"]))

    ignored = dict(parsed["ignored"])
    ignored["unrecorded_weak_signals"] = unrecorded

    return {
        "found": True,
        "layouts": parsed["layouts"],
        "zips_read": parsed["zips_read"],
        "zips_skipped": parsed["zips_skipped"],
        "owner_profile_found": bool(parsed["profile"]["username"] or parsed["profile"]["name"]),
        "owner_inferred": parsed["owner_inferred"],
        "owner_unresolved": bool(parsed["raw_threads_count"] and not parsed["owner_keys"]),
        "people_total": len(carded_users) + len(dm_names_only),
        "people_with_username": len(carded_users),
        "people_name_only": len(dm_names_only),
        "people_by_signal": {
            "followers": len(followers),
            "following": len(following),
            "mutual": len(followers & following),
            "close_friends": len(close_friends),
            "blocked": len(blocked),
            "dm_with_username": len(dm_handles),
            "dm_name_only": len(dm_names_only),
            "uploaded_contacts": len(parsed["uploaded"]),
            "uploaded_with_email": n_up_email,
            "uploaded_with_phone": n_up_phone,
        },
        "conversations": {
            "direct": n_direct,
            "groups": n_groups,
            "messages": n_total_msgs,
            "mine": n_mine,
            "received": n_total_msgs - n_mine,
            "calls": n_calls,
            "voice": n_voice,
            "media": n_media,
            "deleted": n_deleted,
        },
        "social_events": dict(sorted(by_signal.items())),
        "ignored": ignored,
        "unknown_keys": parsed["unknown_keys"],
        "unknown_keys_hidden": parsed["unknown_keys_hidden"],
        "media_only": parsed["media_only"],
    }


# --- SQLite importer -------------------------------------------------------------------


def import_instagram(con, path: Path | None = None) -> dict | None:
    """Rebuild every `'instagram'` row (cards, chats, social events) in a single transaction."""
    from . import sources as _sources, text_index

    folder = _sources_dir() / "instagram"
    zip_paths = [path] if path is not None else find_export(folder)
    if not zip_paths:
        if not _sources._IN_IMPORT_ALL:
            print(i18n.t("Instagram: nenhum zip em sources/instagram/"))
        return None

    try:
        with Export(zip_paths) as export:
            source_name = export.path.name
            n_read_zips = len(export.zips)
            parsed = parse_export(
                export, region=_sources._region(), store_voice_dir=_sources_dir()
            )
    except (zipfile.BadZipFile, OSError):
        print(i18n.t("Instagram: um zip não abre (download incompleto?); mantendo o que já foi importado"))
        return None
    except (ValueError, UnicodeDecodeError):
        print(i18n.t("Instagram: arquivo JSON inválido no zip (download incompleto?); mantendo o que já foi importado"))
        return None

    all_zips_count = 1 if path is not None else (len(list(folder.glob("*.zip"))) if folder.is_dir() else 1)
    if all_zips_count > 1:
        print(i18n.t(
            "Instagram: {read} zip(s) do download mais recente lidos juntos; "
            "{ignored} de downloads anteriores ignorado(s).",
            read=n_read_zips,
            ignored=max(0, all_zips_count - n_read_zips),
        ))

    if not parsed["layouts"]:
        if parsed["media_only"]:
            print(i18n.tn(
                parsed["media_only"]["media_files"],
                "Instagram: o arquivo só traz mídia ({n} foto, vídeo ou áudio); as conversas e as listas de "
                "seguidores não vieram nele. Mantendo o que já foi importado.",
                "Instagram: o arquivo só traz mídia ({n} fotos, vídeos e áudios); as conversas e as listas de "
                "seguidores não vieram nele. Mantendo o que já foi importado.",
            ))
        else:
            print(i18n.t("Instagram: nenhum arquivo do Instagram reconhecido no zip; mantendo o que já foi importado"))
        return None

    if parsed["raw_threads_count"] and not parsed["owner_keys"]:
        print(i18n.t(
            "Instagram: não foi possível identificar quem é você nas conversas "
            "(falta o perfil do dono); mantendo o que já foi importado"
        ))
        return None

    threads = parsed["threads"]
    events = parsed["events"]
    uploaded = parsed["uploaded"]
    participant_cards = parsed["participant_cards"]
    has_follows = any(k in ("follower", "follow") for k, *_ in events)

    # Guard against replacing an existing import with an incomplete multi-part download
    # (for instance, an archive missing the messages zip part).
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    had_chats = bool(
        "chat_threads" in tables
        and con.execute("SELECT 1 FROM chat_threads WHERE source = 'instagram' LIMIT 1").fetchone()
    )
    had_follows = bool(
        "social_events" in tables
        and con.execute(
            "SELECT 1 FROM social_events WHERE source = 'instagram' AND kind IN ('follower', 'follow') LIMIT 1"
        ).fetchone()
    )
    missing = [
        what
        for what, had, has in (
            (i18n.t("conversas"), had_chats, bool(threads)),
            (i18n.t("seguidores"), had_follows, has_follows),
        )
        if had and not has
    ]
    if missing:
        what_missing = i18n.t("{a} nem {b}", a=missing[0], b=missing[1]) if len(missing) == 2 else missing[0]
        print(i18n.t(
            "Instagram: o export não tem {missing}, que a importação anterior tinha (download "
            "dividido em partes? baixe todas para sources/instagram/); mantendo o que já foi importado",
            missing=what_missing,
        ))
        return None

    db.clear_chats(con, "instagram")
    db.clear_cards(con, "instagram")
    db.clear_social(con, "instagram")

    ids: dict[str, int] = {}

    def ensure_identity(ival: str, display_name: str = "", handle: str = "") -> int:
        if ival in ids:
            return ids[ival]
        if not ival.startswith("name:") and not handle:
            handle = ival
        db.add_card(
            con,
            "instagram",
            source_name,
            [("instagram", ival, "", "")],
            name=display_name,
            nickname=handle,
        )
        ids[ival] = db.identity_id(con, "instagram", ival)
        return ids[ival]

    # 1. DM participants first (their 1-to-1 threads often carry both @username and display name).
    for ival, (disp, handle) in sorted(participant_cards.items()):
        ensure_identity(ival, display_name=disp, handle=handle)

    # 2. Strong social connections (followers, following, close friends, follow requests, blocked).
    for kind, _ts, user, _direction in events:
        if kind in STRONG_SOCIAL_KINDS and user not in ids:
            disp, handle = participant_cards.get(user, ("", user))
            ensure_identity(user, display_name=disp, handle=handle or user)

    # 3. Conversations & messages
    msg_rows: list[tuple] = []
    by_year: Counter = Counter()
    n_groups = 0
    n_direct = 0
    for t in threads:
        member_iids = [ids[m] for m in dict.fromkeys(t["members"]) if m in ids]
        if not t["is_group"] and not member_iids:
            continue
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('instagram', ?, ?, ?)",
            (t["ext_id"], t["title"], t["is_group"]),
        )
        tid = cur.lastrowid
        n_groups += int(bool(t["is_group"]))
        n_direct += int(not t["is_group"])
        con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(tid, iid) for iid in member_iids])
        vmedia_map = t.get("voice_media") or {}
        for msg_idx, (ts, sender_val, from_me, kind, text, n_att, n_react) in enumerate(t["messages"]):
            sender_id = None if from_me or not sender_val else ids.get(sender_val)
            vmeta = vmedia_map.get(msg_idx) if kind == "voice" else None
            msg_rows.append((tid, ts, sender_id, from_me, kind, text, n_att, n_react, vmeta))
            if ts:
                by_year[(datetime.fromtimestamp(ts, timezone.utc).year, from_me)] += 1

    voice.insert_chat_messages_with_media(con, msg_rows)

    # 4. Social events (deduplicated; weak signals attach to known accounts only)
    social_rows: list[tuple] = []
    seen_social: set[tuple] = set()
    by_kind: Counter = Counter()
    for kind, ts, user, direction in events:
        iid = ids.get(user) if kind in WEAK_SOCIAL_KINDS else ensure_identity(user, handle=user)
        if iid is None:
            continue
        sig = (kind, ts, iid, direction)
        if sig in seen_social:
            continue
        seen_social.add(sig)
        social_rows.append(("instagram", kind, ts, iid, direction))
        by_kind[f"{kind}/{direction}"] += 1

    con.executemany(
        "INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES (?, ?, ?, ?, ?)",
        social_rows,
    )

    # 5. Uploaded address book (`synced_contacts`)
    n_phone = 0
    n_email = 0
    for item in uploaded:
        db.add_card(
            con,
            "instagram",
            "synced_contacts",
            item["identities"],
            name=item["name"],
            given=item["given"] or None,
            family=item["family"] or None,
        )
        n_phone += any(k == "phone" for k, *_ in item["identities"])
        n_email += any(k == "email" for k, *_ in item["identities"])

    if owner_u := parsed["profile"]["username"]:
        db.set_meta(con, "instagram_owner_username", owner_u)

    now = int(time.time())
    db.set_meta(con, "imported_at:instagram", now)
    db.record_seen(con, now)
    con.commit()

    if not _sources._IN_IMPORT_ALL:
        text_index.sync_if_present(con, chat=True, email=False)

    followers_set = {u for k, _ts, u, _d in events if k == "follower"}
    following_set = {u for k, _ts, u, _d in events if k == "follow"}
    close_set = {u for k, _ts, u, _d in events if k == "close_friend"}
    blocked_set = {u for k, _ts, u, _d in events if k == "block"}

    n_with_handle = sum(1 for k in ids if not k.startswith("name:"))
    n_by_name = sum(1 for k in ids if k.startswith("name:"))
    mine = sum(r[3] for r in msg_rows)
    calls = sum(1 for r in msg_rows if r[4] == "call")

    result = {
        "layouts": parsed["layouts"],
        "people": len(ids),
        "with_handle": n_with_handle,
        "by_name": n_by_name,
        "direct": n_direct,
        "groups": n_groups,
        "mine": mine,
        "received": len(msg_rows) - mine,
        "calls": calls,
        "skipped_threads": parsed["ignored"]["skipped_threads"],
        "system_notices": parsed["ignored"]["system_notices"],
        "followers": len(followers_set),
        "following": len(following_set),
        "mutual": len(followers_set & following_set),
        "close_friends": len(close_set),
        "blocked": len(blocked_set),
        "social": dict(by_kind),
        "by_year": dict(by_year),
        "uploaded": len(uploaded),
        "uploaded_phone": n_phone,
        "uploaded_email": n_email,
    }
    _report(result)
    return result


def _report(r: dict) -> None:
    print(i18n.t(
        "Instagram: {people} pessoas ({with_handle} com @usuário, {by_name} só pelo nome); "
        "{direct} conversas individuais e {groups} grupos "
        "({skipped} sem pessoa identificável ficaram de fora); "
        "{mine} mensagens suas e {received} recebidas, {calls} ligações; "
        "{notices} avisos de sistema descartados.",
        people=i18n.fmt_num(r["people"]),
        with_handle=i18n.fmt_num(r["with_handle"]),
        by_name=i18n.fmt_num(r["by_name"]),
        direct=i18n.fmt_num(r["direct"]),
        groups=i18n.fmt_num(r["groups"]),
        skipped=i18n.fmt_num(r["skipped_threads"]),
        mine=i18n.fmt_num(r["mine"]),
        received=i18n.fmt_num(r["received"]),
        calls=i18n.fmt_num(r["calls"]),
        notices=i18n.fmt_num(r["system_notices"]),
    ))
    print("  " + i18n.t(
        "Instagram: seguindo {following}, seguidores {followers}, mútuos {mutual}, "
        "amigos próximos {close_friends}, bloqueados {blocked}.",
        following=i18n.fmt_num(r["following"]),
        followers=i18n.fmt_num(r["followers"]),
        mutual=i18n.fmt_num(r["mutual"]),
        close_friends=i18n.fmt_num(r["close_friends"]),
        blocked=i18n.fmt_num(r["blocked"]),
    ))
    years = sorted({y for y, _ in r["by_year"]})
    if years:
        print("  " + i18n.t("Mensagens por ano (suas / recebidas):"))
        for y in years:
            print(f"    {y}: {i18n.fmt_num(r['by_year'].get((y, 1), 0)):>6} / {i18n.fmt_num(r['by_year'].get((y, 0), 0)):>6}")
    if r["social"]:
        signals = ", ".join(f"{k} {i18n.fmt_num(v)}" for k, v in sorted(r["social"].items(), key=lambda kv: -kv[1]))
        print("  " + i18n.t("Sinais de relação por tipo/direção: {signals}", signals=signals))
    if r["uploaded"]:
        print("  " + i18n.t(
            "Agenda enviada ao Instagram: {uploaded} contatos, "
            "{email} com e-mail, {phone} com telefone.",
            uploaded=i18n.fmt_num(r["uploaded"]),
            email=i18n.fmt_num(r["uploaded_email"]),
            phone=i18n.fmt_num(r["uploaded_phone"]),
        ))


# --- command line ----------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser(
        "instagram",
        help="importa o arquivo do Instagram (sources/instagram/*.zip): seguidores, "
             "conversas, amigos próximos e a agenda enviada",
    )
    return ["instagram"]


def run(args) -> None:
    if args.cmd == "instagram":
        from . import text_index

        con = db.connect()
        import_instagram(con)
        text_index.sync(con, chat=True, email=False)
        con.close()
