#!/usr/bin/env python3
"""Saudade relay for macOS.

Runs on the computer where the messaging apps are, every few hours (launchd). It reads the
apps' local databases and sends them to the machine that runs Saudade, over ssh, with
a key that can only write into one folder there (rrsync, write only). That machine never gets a
password, session or key of your accounts.

  WhatsApp Desktop   ChatStorage.sqlite and ContactsV2.sqlite, copied as they are (the same
                     format as the phone's, which Saudade already reads), and the
                     profile pictures it keeps (Media/Profile)
  Signal Desktop     the database is encrypted; its key is in your Keychain. The relay opens it
                     here (sqlcipher) and sends only contacts, groups and messages in a small
                     format of its own: no keys, no sessions, no attachment files (only how
                     many a message has, and a voice message's length).
  Gmail              optional OAuth 2.0 read-only login (gmail.readonly); refresh tokens stay in
                     your Keychain and new messages are sent as Takeout-style incremental mboxes.

  python3 mac_relay.py install --host USER@HOST --dest /path/to/sources/relay
  python3 mac_relay.py whatsapp-app   the small app that copies WhatsApp's files, so Full Disk
                                      Access goes to it alone and never to Python
  python3 mac_relay.py gmail-login --client /path/to/client.json [--since YYYY-MM-DD]
  python3 mac_relay.py gmail-logout ADDRESS
  python3 mac_relay.py check       what it can read (counts only)
  python3 mac_relay.py run         read and send now
  python3 mac_relay.py update      after a newer version of this file arrived (git pull): put it
                                   in place of the scheduled copy, then read and send now
  python3 mac_relay.py uninstall

Standard library only (Python 3.9, as macOS ships it). Needs `brew install sqlcipher` for Signal.
"""

from __future__ import annotations

import argparse
import base64
import email
import fcntl
import hashlib
import json
import os
import plistlib
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.header import Header
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

VERSION = 1
SIGNAL_FORMAT = "1"
HOME = Path.home()
CONF_DIR = HOME / ".config" / "contacts-relay"
CONF = CONF_DIR / "config.json"
GOOGLE_CLIENT = CONF_DIR / "google-client.json"
GMAIL_STATE = CONF_DIR / "gmail.json"
KEY = CONF_DIR / "id_ed25519"
SCRIPT = CONF_DIR / "mac_relay.py"
OUT = HOME / "Library" / "Caches" / "contacts-relay" / "out"
LOG = HOME / "Library" / "Logs" / "contacts-relay.log"
LABEL = "org.saudade.relay"
PLIST = HOME / "Library" / "LaunchAgents" / f"{LABEL}.plist"
WHATSAPP = HOME / "Library" / "Group Containers" / "group.net.whatsapp.WhatsApp.shared"
SIGNAL = HOME / "Library" / "Application Support" / "Signal"
APP = HOME / "Applications" / "Saudade Sync.app"
OLD_APP = HOME / "Applications" / "Saudade WhatsApp Copy.app"   # its first name
OPEN = "/usr/bin/open"
APP_ID = "org.saudade.sync"
APP_SOURCE = Path(__file__).resolve().parent / "whatsapp_copy.c"
APP_WAIT = 600   # seconds: a long history takes a while, and macOS may be asking something
SOURCES = ("whatsapp", "signal", "gmail")
OK_KEYS = {"whatsapp": "wa_ok", "signal": "signal_ok", "gmail": "gmail_ok"}
CALL_ANSWERED = {"Accepted", "Joined", "JoinedAdhoc"}
SECURITY = "/usr/bin/security" if os.access("/usr/bin/security", os.X_OK) else "security"

KEYCHAIN_GMAIL = "org.saudade.relay.gmail"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
GMAIL_TOKEN_URI = "https://oauth2.googleapis.com/token"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
GMAIL_CAP = 2000
GMAIL_PAUSE = 0.25  # about 4 messages a second, well under Gmail's per-user limit
GMAIL_RETRIES = 4
GMAIL_BACKOFF = 1.0
GMAIL_LOGIN_TIMEOUT = 300
ATTACHMENT_MAX = 1_000_000

TAKEOUT_LABELS = {
    "INBOX": "Inbox",
    "SENT": "Sent",
    "DRAFT": "Drafts",
    "SPAM": "Spam",
    "TRASH": "Trash",
    "CHAT": "Chat",
    "STARRED": "Starred",
    "IMPORTANT": "Important",
    "UNREAD": "Unread",
    "CATEGORY_PERSONAL": "Category Personal",
    "CATEGORY_SOCIAL": "Category Social",
    "CATEGORY_PROMOTIONS": "Category Promotions",
    "CATEGORY_UPDATES": "Category Updates",
    "CATEGORY_FORUMS": "Category Forums",
}
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

MESSAGES = {
    "pt": {
        "installed": "Instalado: roda a cada {hours} h (e ao entrar no Mac). Registro em {log}.",
        "first_run": "Agora rode uma vez à mão, para o macOS pedir as permissões:\n  python3 {script} run",
        "fda": "WhatsApp: sem permissão para ler {path}. Na pasta do Saudade, instale o Saudade Sync, para dar\n"
               "  a permissão só a ele e não ao Python: python3 relay/mac_relay.py whatsapp-app",
        "app_denied": "WhatsApp: o Saudade Sync está sem permissão. Ligue-o em Ajustes do Sistema > Privacidade e\n"
                      "  Segurança > Acesso Total ao Disco (+ e escolha {app}).",
        "app_silent": "WhatsApp: o Saudade Sync não respondeu ({app}). Veja se o macOS está perguntando algo.",
        "app_failed": "WhatsApp: o Saudade Sync não conseguiu copiar as conversas.",
        "app_ready": "Saudade Sync pronto: {app}\n"
                     "1. Na tela que abriu (Acesso Total ao Disco), arraste esse app do Finder para a lista e ligue a chave.\n"
                     "2. Tire da mesma lista o Python (python3.x ou Python): ele não precisa mais.\n"
                     "3. Teste: python3 {script} run",
        "app_same": "O Saudade Sync já está em dia; a permissão dele continua valendo.",
        "app_tools": "Não consegui montar o app ({reason}). Instale as ferramentas da Apple: xcode-select --install",
        "app_only_mac": "O Saudade Sync só existe no macOS.",
        "no_whatsapp": "WhatsApp: o WhatsApp Desktop não está neste Mac ({path}).",
        "no_signal": "Signal: o Signal Desktop não está neste Mac ({path}).",
        "no_sqlcipher": "Signal: falta o sqlcipher. Rode: brew install sqlcipher",
        "keychain": "Signal: não consegui a chave no Chaves ({reason}). Na pergunta do macOS, escolha 'Permitir sempre'.",
        "bad_key": "Signal: a chave não abriu o banco ({reason}).",
        "wa_ok": "WhatsApp: {chats:,} conversas, {messages:,} mensagens, {photos:,} fotos de perfil.",
        "signal_ok": "Signal: {contacts:,} contatos, {groups:,} grupos, {messages:,} mensagens "
                     "({with_files:,} com anexo, {voice:,} de voz).",
        "gmail_ok": "Gmail: {accounts:,} conta(s), {messages:,} mensagens novas.",
        "gmail_limited": "Gmail: o Google pediu uma pausa; o restante vem na próxima entrega.",
        "gmail_waiting": "Gmail: conclua o login no navegador para autorizar a leitura.",
        "gmail_browser_ok": "Login concluído. Pode fechar esta aba.",
        "gmail_browser_err": "Login não concluído. Pode fechar esta aba e tentar de novo no terminal.",
        "gmail_logged_in": "Gmail conectado ({accounts} conta(s) ativa(s); início em {since}).",
        "gmail_logged_out": "Conta do Gmail desconectada ({accounts} conta(s) restante(s)).",
        "gmail_not_found": "Gmail: essa conta não estava conectada.",
        "gmail_no_client": "Gmail: falta o arquivo OAuth do Google Cloud (passe --client /caminho/client_secret.json).",
        "gmail_bad_client": "Gmail: o arquivo OAuth não é um cliente do tipo 'App para computador' ({reason}).",
        "gmail_bad_date": "Gmail: data inválida ({date}); use AAAA-MM-DD.",
        "gmail_timeout": "Gmail: tempo esgotado esperando a resposta do navegador.",
        "gmail_denied": "Gmail: autorização recusada ou inválida ({reason}).",
        "gmail_no_token": "Gmail: o Google não devolveu um refresh token. Tente gmail-login de novo.",
        "gmail_no_profile": "Gmail: não foi possível ler o perfil da conta.",
        "gmail_keychain": "Gmail: falha ao acessar o Chaves do macOS ({reason}).",
        "gmail_api": "Gmail: falha na comunicação com a API ({reason}).",
        "sent": "Enviado para {host}: {parts}.",
        "send_failed": "Falhou o envio para {host} ({reason}).",
        "nothing": "Nada para enviar.",
        "busy": "Outra rodada já está em andamento.",
        "key_added": "Chave do sincronizador autorizada em {host} (só grava em {dest}).",
        "uninstalled": "Desinstalado. Em {host}, apague de ~/.ssh/authorized_keys a linha que termina em contacts-relay.",
        "not_installed": "Ainda não instalado: rode install primeiro.",
        "updated": "Sincronizador atualizado: a cópia agendada agora é esta versão.",
        "update_same": "A cópia agendada já é esta versão.",
    },
    "en": {
        "installed": "Installed: runs every {hours} h (and at login). Log in {log}.",
        "first_run": "Now run it once by hand, so macOS asks for the permissions:\n  python3 {script} run",
        "fda": "WhatsApp: no permission to read {path}. In Saudade's folder, install Saudade Sync, so that it\n"
               "  alone gets the permission and Python does not: python3 relay/mac_relay.py whatsapp-app",
        "app_denied": "WhatsApp: Saudade Sync has no permission. Turn it on in System Settings > Privacy & Security >\n"
                      "  Full Disk Access (+ and choose {app}).",
        "app_silent": "WhatsApp: Saudade Sync did not answer ({app}). Check whether macOS is asking something.",
        "app_failed": "WhatsApp: Saudade Sync could not copy the conversations.",
        "app_ready": "Saudade Sync ready: {app}\n"
                     "1. On the screen that opened (Full Disk Access), drag that app from Finder into the list and turn it on.\n"
                     "2. Remove Python (python3.x or Python) from the same list: it no longer needs it.\n"
                     "3. Test: python3 {script} run",
        "app_same": "Saudade Sync is already up to date; its permission still holds.",
        "app_tools": "Could not build the app ({reason}). Install Apple's tools: xcode-select --install",
        "app_only_mac": "Saudade Sync only exists on macOS.",
        "no_whatsapp": "WhatsApp: WhatsApp Desktop is not on this Mac ({path}).",
        "no_signal": "Signal: Signal Desktop is not on this Mac ({path}).",
        "no_sqlcipher": "Signal: sqlcipher is missing. Run: brew install sqlcipher",
        "keychain": "Signal: could not get the key from the Keychain ({reason}). When macOS asks, choose 'Always Allow'.",
        "bad_key": "Signal: the key did not open the database ({reason}).",
        "wa_ok": "WhatsApp: {chats:,} chats, {messages:,} messages, {photos:,} profile pictures.",
        "signal_ok": "Signal: {contacts:,} contacts, {groups:,} groups, {messages:,} messages "
                     "({with_files:,} with attachments, {voice:,} voice).",
        "gmail_ok": "Gmail: {accounts:,} account(s), {messages:,} new messages.",
        "gmail_limited": "Gmail: Google asked to slow down; the rest comes with the next delivery.",
        "gmail_waiting": "Gmail: finish signing in in your browser to authorize read-only access.",
        "gmail_browser_ok": "Sign-in complete. You can close this tab.",
        "gmail_browser_err": "Sign-in failed. You can close this tab and try again in the terminal.",
        "gmail_logged_in": "Gmail signed in ({accounts} active account(s); starting from {since}).",
        "gmail_logged_out": "Gmail account signed out ({accounts} account(s) remaining).",
        "gmail_not_found": "Gmail: that account was not signed in.",
        "gmail_no_client": "Gmail: missing Google Cloud OAuth file (pass --client /path/to/client_secret.json).",
        "gmail_bad_client": "Gmail: the OAuth file is not a 'Desktop app' client ({reason}).",
        "gmail_bad_date": "Gmail: invalid date ({date}); use YYYY-MM-DD.",
        "gmail_timeout": "Gmail: timed out waiting for the browser redirect.",
        "gmail_denied": "Gmail: authorization denied or invalid ({reason}).",
        "gmail_no_token": "Gmail: Google did not return a refresh token. Try gmail-login again.",
        "gmail_no_profile": "Gmail: could not read the account profile.",
        "gmail_keychain": "Gmail: could not access the macOS Keychain ({reason}).",
        "gmail_api": "Gmail: API request failed ({reason}).",
        "sent": "Sent to {host}: {parts}.",
        "send_failed": "Sending to {host} failed ({reason}).",
        "nothing": "Nothing to send.",
        "busy": "Another run is in progress.",
        "key_added": "Relay key authorized on {host} (it can only write into {dest}).",
        "uninstalled": "Uninstalled. On {host}, delete the line ending in contacts-relay from ~/.ssh/authorized_keys.",
        "not_installed": "Not installed yet: run install first.",
        "updated": "Relay updated: the scheduled copy is now this version.",
        "update_same": "The scheduled copy is already this version.",
    },
}


class Problem(Exception):
    """Something the owner can fix; the message says how."""


class RateLimited(Problem):
    """Google asked us to slow down and kept asking after the retries."""


def lang(config: dict | None = None) -> str:
    chosen = (config or {}).get("lang") or os.environ.get("LANG", "")
    return "pt" if chosen.lower().startswith("pt") else "en"


def say(key: str, config: dict | None = None, **params) -> str:
    return MESSAGES[lang(config)][key].format(**params)


def log(line: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def load_config() -> dict:
    try:
        return json.loads(CONF.read_text())
    except (OSError, ValueError):
        return {}


def write_private(path: Path, text: str) -> None:
    """Write a config or state file atomically with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    f = os.fdopen(fd, "w", encoding="utf-8")
    try:
        with f:
            os.chmod(tmp, 0o600)
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise


# --- WhatsApp Desktop -----------------------------------------------------------------------


def copy_sqlite(source: Path, target: Path) -> None:
    """A consistent copy of a live SQLite database (the app may be writing): the backup API."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.replace(tmp, target)


def copy_with_app(config: dict | None = None) -> Path:
    """Have the copy app (whatsapp_copy.c) bring WhatsApp's files into OUT/whatsapp -> that folder.
    `open` starts it on its own: were it a child of this Python, macOS would ask Python for the
    permission. It takes no arguments and leaves one word in status.txt."""
    target = OUT / "whatsapp"
    target.mkdir(parents=True, exist_ok=True)
    status = target / "status.txt"
    status.unlink(missing_ok=True)
    try:
        subprocess.run([OPEN, "-g", "-j", str(APP)], check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        raise Problem(say("app_silent", config, app=APP)) from None
    deadline = time.monotonic() + APP_WAIT
    while not status.exists():
        if time.monotonic() > deadline:
            raise Problem(say("app_silent", config, app=APP))
        time.sleep(0.5)
    word = status.read_text().strip()
    status.unlink(missing_ok=True)
    if word == "denied":
        raise Problem(say("app_denied", config, app=APP))
    if word == "missing":
        raise Problem(say("no_whatsapp", config, path=WHATSAPP))
    if word != "ok":
        raise Problem(say("app_failed", config))
    return target


def _whatsapp_counts(folder: Path) -> tuple[int, int]:
    con = sqlite3.connect(folder / "ChatStorage.sqlite")
    try:
        return (con.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0],
                con.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0])
    finally:
        con.close()


def whatsapp(out: Path, folder: Path = WHATSAPP, config: dict | None = None) -> dict:
    if folder == WHATSAPP and APP.exists():   # never read the container from here: Python has no permission
        copied = copy_with_app(config)
        try:
            chats, messages = _whatsapp_counts(copied)
            photos = sum(1 for _ in (copied / "Profile").iterdir()) if (copied / "Profile").is_dir() else 0
        finally:
            if out != OUT:                    # `check` only counts
                forget_conversations(OUT)
        return {"ok": True, "chats": chats, "messages": messages, "photos": photos}
    chat = folder / "ChatStorage.sqlite"
    if not folder.exists():
        raise Problem(say("no_whatsapp", config, path=folder))
    try:
        with chat.open("rb"):
            pass
    except PermissionError:
        raise Problem(say("fda", config, path=folder)) from None
    except FileNotFoundError:
        raise Problem(say("no_whatsapp", config, path=chat)) from None
    copy_sqlite(chat, out / "whatsapp" / "ChatStorage.sqlite")
    if (folder / "ContactsV2.sqlite").is_file():
        copy_sqlite(folder / "ContactsV2.sqlite", out / "whatsapp" / "ContactsV2.sqlite")
    chats, messages = _whatsapp_counts(out / "whatsapp")
    return {"ok": True, "chats": chats, "messages": messages, "photos": profile_photos(folder, out / "whatsapp" / "Profile")}


PHOTO_MAX = 2_000_000


def profile_photos(folder: Path, target: Path) -> int:
    """The profile pictures WhatsApp keeps (Media/Profile), copied only when new or changed, so the
    next send moves only those. A file bigger than PHOTO_MAX is not a profile picture."""
    source = folder / "Media" / "Profile"
    if not source.is_dir():
        return 0
    target.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in source.iterdir():
        try:
            st = f.stat()
        except OSError:
            continue
        if not f.is_file() or st.st_size > PHOTO_MAX or f.name.startswith("."):
            continue
        t = target / f.name
        if not t.exists() or t.stat().st_size != st.st_size or int(t.stat().st_mtime) != int(st.st_mtime):
            shutil.copy2(f, t)
        n += 1
    return n


# --- Signal Desktop -------------------------------------------------------------------------


def sqlcipher_path() -> str | None:
    for path in ("/opt/homebrew/bin/sqlcipher", "/usr/local/bin/sqlcipher"):
        if os.access(path, os.X_OK):
            return path
    return shutil.which("sqlcipher")


def decrypt_safe_storage(encrypted_hex: str, password: str) -> str:
    """Electron's safeStorage on macOS (Chromium's 'v10'): AES-128-CBC with a key derived from
    the Keychain password (PBKDF2-SHA1, salt 'saltysalt', 1003 rounds) and an IV of 16 spaces.
    No AES in Python's standard library: the system's openssl does it."""
    blob = bytes.fromhex(encrypted_hex)
    if not blob.startswith(b"v10"):
        raise Problem("formato de chave desconhecido")
    key = hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, 16)
    done = subprocess.run(["/usr/bin/openssl", "enc", "-d", "-aes-128-cbc", "-K", key.hex(), "-iv", "20" * 16],
                          input=blob[3:], capture_output=True, timeout=30)
    if done.returncode != 0:
        raise Problem("openssl: " + done.stderr.decode(errors="replace").strip()[:80])
    return done.stdout.decode().strip()


def signal_key(folder: Path = SIGNAL, config: dict | None = None) -> str:
    try:
        conf = json.loads((folder / "config.json").read_text())
    except (OSError, ValueError):
        raise Problem(say("no_signal", config, path=folder)) from None
    if conf.get("key"):
        return conf["key"]
    if not conf.get("encryptedKey"):
        raise Problem(say("keychain", config, reason="config.json sem chave"))
    try:
        done = subprocess.run([SECURITY, "find-generic-password", "-w", "-s", "Signal Safe Storage"],
                              capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise Problem(say("keychain", config, reason="sem resposta")) from None
    if done.returncode != 0:
        raise Problem(say("keychain", config, reason=f"security {done.returncode}"))
    return decrypt_safe_storage(conf["encryptedKey"], done.stdout.strip())


def _sql_path(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def signal_read(folder: Path, key_hex: str, work: Path, config: dict | None = None) -> dict:
    """Read the tables the import needs out of the encrypted database, as JSON, read-only."""
    tool = sqlcipher_path()
    if tool is None:
        raise Problem(say("no_sqlcipher", config))
    if not all(c in "0123456789abcdefABCDEF" for c in key_hex) or len(key_hex) not in (64, 96):
        raise Problem(say("bad_key", config, reason="chave em formato inesperado"))
    queries = {
        "conversations": "SELECT * FROM conversations;",
        "messages": "SELECT * FROM messages WHERE type IN ('incoming', 'outgoing', 'call-history');",
        "items": "SELECT * FROM items WHERE id = 'uuid_id';",
        "calls": "SELECT * FROM callsHistory;",
        # Recent versions keep a message's attachments in a table of their own (and, later still,
        # an audio's length there). Only what says how many there are and which one is a voice
        # message: no paths, no keys. The second query is for a version without `duration`.
        "attachments": "SELECT messageId, contentType, flags, duration FROM message_attachments"
                       " WHERE attachmentType = 'attachment' AND editHistoryIndex = -1;",
        "attachments_basic": "SELECT messageId, contentType, flags FROM message_attachments"
                             " WHERE attachmentType = 'attachment' AND editHistoryIndex = -1;",
    }
    script = [f"PRAGMA key = \"x'{key_hex}'\";", ".mode json"]
    for name, query in queries.items():
        script += [f".once {_sql_path(work / (name + '.json'))}", query]
    done = subprocess.run([tool, "-readonly", str(folder / "sql" / "db.sqlite")], input="\n".join(script) + "\n",
                          capture_output=True, text=True, timeout=1800)
    if not (work / "conversations.json").exists():
        errors = (done.stderr or "").strip().splitlines()
        raise Problem(say("bad_key", config, reason=errors[-1][:80] if errors else f"sqlcipher {done.returncode}"))
    tables = {}
    for name in queries:
        path = work / (name + ".json")
        text = path.read_text() if path.exists() else ""
        tables[name] = json.loads(text) if text.strip() else []
    basic = tables.pop("attachments_basic")
    tables["attachments"] = tables["attachments"] or basic
    return tables


def _json(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        out = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def _service_id(value) -> str | None:
    """A Signal service id as Saudade keeps it: the ACI in lowercase, a PNI as 'pni:…'."""
    if not value:
        return None
    value = str(value).strip()
    if value.upper().startswith("PNI:"):
        return "pni:" + value[4:].lower()
    return value.lower()


def _full(*parts) -> str:
    return " ".join(p.strip() for p in parts if isinstance(p, str) and p.strip())


VOICE_FLAG = 1  # Signal's AttachmentPointer.Flags.VOICE_MESSAGE


def _is_voice(attachment) -> bool:
    """An attachment recorded in the app as a voice message (audio, with Signal's voice mark)."""
    if not isinstance(attachment, dict):
        return False
    flags = attachment.get("flags")
    return (str(attachment.get("contentType") or "").lower().startswith("audio/")
            and isinstance(flags, int) and not isinstance(flags, bool) and bool(flags & VOICE_FLAG))


def _seconds(attachment) -> int | None:
    """A voice message's length in whole seconds, when Signal Desktop wrote it down."""
    value = attachment.get("duration") if isinstance(attachment, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 < value < 86400):
        return None
    return max(1, round(value))


def signal_normalize(tables: dict, target: Path) -> dict:
    """Signal Desktop's rows -> the relay's small format (contacts, groups, messages, meta).
    A group keeps only a hash of its master key, as the import names groups; the owner's own
    'Note to Self' is left out. A message's attachments come from its own row in older versions
    and from the attachments table in recent ones: only their number, and for a voice message
    its kind and length, go into the small format."""
    owner = None
    for item in tables.get("items") or []:
        value = _json(item.get("json")).get("value") or item.get("value")
        if isinstance(value, str):
            owner = _service_id(value.split(".")[0])
    calls = {}
    for c in tables.get("calls") or []:
        calls[c.get("callId")] = c
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    out = sqlite3.connect(tmp)
    out.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE contacts (conv_id TEXT PRIMARY KEY, aci TEXT, e164 TEXT, name TEXT, profile_name TEXT);
        CREATE TABLE groups (conv_id TEXT PRIMARY KEY, ref TEXT, title TEXT, members TEXT);
        CREATE TABLE messages (id TEXT, conv_id TEXT, sent_at INTEGER, from_me INTEGER, author_aci TEXT,
                               kind TEXT, text TEXT, n_att INTEGER, n_reactions INTEGER, seconds INTEGER);
    """)
    counts = {"contacts": 0, "groups": 0, "messages": 0, "with_files": 0, "voice": 0}
    in_table = {}
    for a in tables.get("attachments") or []:
        if isinstance(a, dict) and a.get("messageId"):
            in_table.setdefault(a["messageId"], []).append(a)
    kinds = {}
    for row in tables.get("conversations") or []:
        j = _json(row.get("json"))
        kind = row.get("type") or j.get("type")
        kinds[row.get("id")] = kind
        if kind == "private":
            aci = _service_id(row.get("serviceId") or row.get("uuid") or j.get("serviceId") or j.get("uuid"))
            if aci and aci == owner:
                kinds[row.get("id")] = "self"
                continue
            e164 = row.get("e164") or j.get("e164")
            name = (row.get("name") or j.get("name") or _full(j.get("nicknameGivenName"), j.get("nicknameFamilyName"))
                    or _full(j.get("systemGivenName"), j.get("systemFamilyName")))
            profile = (row.get("profileFullName") or j.get("profileFullName")
                       or _full(row.get("profileName") or j.get("profileName"),
                                row.get("profileFamilyName") or j.get("profileFamilyName")))
            if not (aci or e164):
                continue
            out.execute("INSERT INTO contacts VALUES (?, ?, ?, ?, ?)", (row.get("id"), aci, e164, name or None, profile or None))
            counts["contacts"] += 1
        elif kind == "group":
            master = j.get("masterKey")
            ref = None
            if master:
                try:
                    ref = "group:" + hashlib.sha256(base64.b64decode(master)).hexdigest()[:24]
                except (ValueError, TypeError):
                    ref = None
            members = [_service_id(m.get("aci") or m.get("uuid") or m.get("serviceId"))
                       for m in (j.get("membersV2") or []) if isinstance(m, dict)]
            out.execute("INSERT INTO groups VALUES (?, ?, ?, ?)",
                        (row.get("id"), ref, row.get("name") or j.get("name"), json.dumps([m for m in members if m])))
            counts["groups"] += 1
    rows = []
    for row in tables.get("messages") or []:
        conv = row.get("conversationId")
        if kinds.get(conv) not in ("private", "group"):
            continue
        j = _json(row.get("json"))
        if row.get("isStory") or j.get("isStory"):
            continue
        mtype = row.get("type") or j.get("type")
        sent_at = row.get("sent_at") or j.get("sent_at") or row.get("received_at") or j.get("received_at")
        author = None
        text = None
        seconds = None
        n_att = n_reactions = 0
        if mtype in ("incoming", "outgoing"):
            from_me = mtype == "outgoing"
            body = row.get("body") if row.get("body") is not None else j.get("body")
            attachments = j.get("attachments") or in_table.get(row.get("id")) or []
            if not isinstance(attachments, list):
                attachments = []
            n_att = len(attachments)
            voice = next((a for a in attachments if _is_voice(a)), None)
            reactions = j.get("reactions") or []
            n_reactions = len(reactions) if isinstance(reactions, list) else 0
            if j.get("deletedForEveryone") or row.get("isErased") or j.get("isErased"):
                kind, body = "deleted", None
            elif j.get("sticker"):
                kind = "sticker"
            elif body:
                kind = "text"
            elif voice is not None:
                kind, seconds = "voice", _seconds(voice)
            elif n_att or row.get("isViewOnce") or j.get("isViewOnce"):
                kind = "media"
            elif j.get("contact"):
                kind = "contact"
            else:
                kind = "other"
            text = body or None
            if not from_me:
                author = _service_id(row.get("sourceServiceId") or row.get("sourceUuid")
                                     or j.get("sourceServiceId") or j.get("sourceUuid"))
        elif mtype == "call-history":
            call = calls.get(row.get("callId") or j.get("callId") or (j.get("callHistoryDetails") or {}).get("callId"))
            if not call:
                continue
            from_me = call.get("direction") == "Outgoing"
            kind = "call" if call.get("status") in CALL_ANSWERED else "other"
            if not from_me:
                author = _service_id(call.get("ringerId")) if call.get("mode") != "Direct" else None
            sent_at = call.get("timestamp") or sent_at
        else:
            continue
        if not sent_at:
            continue
        rows.append((row.get("id"), conv, int(sent_at), int(from_me), author, kind, text, n_att, n_reactions, seconds))
    out.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    counts["messages"] = len(rows)
    counts["with_files"] = sum(1 for r in rows if r[7])
    counts["voice"] = sum(1 for r in rows if r[5] == "voice")
    out.executemany("INSERT INTO meta VALUES (?, ?)", [("format", SIGNAL_FORMAT), ("exported_at", str(int(time.time())))])
    out.commit()
    out.close()
    os.replace(tmp, target)
    return counts


def signal(out: Path, folder: Path = SIGNAL, config: dict | None = None) -> dict:
    if not (folder / "sql" / "db.sqlite").is_file():
        raise Problem(say("no_signal", config, path=folder))
    key = signal_key(folder, config)
    with tempfile.TemporaryDirectory(prefix="contacts-relay-") as work:  # 0700, removed at the end
        tables = signal_read(folder, key, Path(work), config)
        counts = signal_normalize(tables, out / "signal" / "signal-desktop.sqlite")
    return {"ok": True, **counts}


# --- Gmail (OAuth 2.0 loopback + PKCE, incremental mbox) ------------------------------------


def account_slug(address: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "_", address.strip().lower()).strip("_") or "account"


def load_gmail_state() -> dict:
    try:
        data = json.loads(GMAIL_STATE.read_text())
    except (OSError, ValueError):
        return {"accounts": {}}
    accounts = data.get("accounts") if isinstance(data, dict) else None
    return {"accounts": dict(accounts)} if isinstance(accounts, dict) else {"accounts": {}}


def save_gmail_checkpoints(checkpoints: dict) -> None:
    if not checkpoints:
        return
    state = load_gmail_state()
    for address, acct in checkpoints.items():
        if address in state["accounts"]:
            state["accounts"][address] = acct
    write_private(GMAIL_STATE, json.dumps(state, indent=2))


def _parse_google_client(raw_text: str, config: dict | None = None) -> dict:
    try:
        data = json.loads(raw_text)
    except ValueError:
        raise Problem(say("gmail_bad_client", config, reason="JSON")) from None
    if not isinstance(data, dict):
        raise Problem(say("gmail_bad_client", config, reason="JSON"))
    if "web" in data and "installed" not in data:
        raise Problem(say("gmail_bad_client", config, reason="web"))
    node = data.get("installed") if isinstance(data.get("installed"), dict) else data
    client_id = (node.get("client_id") or "").strip() if isinstance(node, dict) else ""
    if not client_id:
        raise Problem(say("gmail_bad_client", config, reason="client_id"))
    secret = (node.get("client_secret") or "").strip()
    return {
        "client_id": client_id,
        "client_secret": secret or None,
        "auth_uri": (node.get("auth_uri") or GMAIL_AUTH_URI).strip(),
        "token_uri": (node.get("token_uri") or GMAIL_TOKEN_URI).strip(),
    }


def load_google_client(client_path: Path | None = None, config: dict | None = None) -> dict:
    if client_path is not None:
        src = Path(client_path).expanduser()
        try:
            raw_text = src.read_text(encoding="utf-8")
        except OSError:
            raise Problem(say("gmail_no_client", config)) from None
        parsed = _parse_google_client(raw_text, config)
        write_private(GOOGLE_CLIENT, raw_text)
        return parsed
    try:
        raw_text = GOOGLE_CLIENT.read_text(encoding="utf-8")
    except OSError:
        raise Problem(say("gmail_no_client", config)) from None
    return _parse_google_client(raw_text, config)


def _validate_since(since: str | None, config: dict | None = None) -> str:
    if since is None:
        return (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    value = since.strip()
    try:
        if len(value) != 10:
            raise ValueError(value)
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise Problem(say("gmail_bad_date", config, date=value[:40])) from None
    return value


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _open_browser(url: str) -> None:
    subprocess.run(["open", url], check=False)


def keychain_set_gmail(address: str, refresh_token: str, config: dict | None = None) -> None:
    try:
        done = subprocess.run(
            [SECURITY, "add-generic-password", "-U", "-s", KEYCHAIN_GMAIL, "-a", address, "-w", refresh_token],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Problem(say("gmail_keychain", config, reason=type(exc).__name__)) from None
    if done.returncode != 0:
        raise Problem(say("gmail_keychain", config, reason=f"security {done.returncode}"))


def keychain_get_gmail(address: str, config: dict | None = None) -> str:
    try:
        done = subprocess.run(
            [SECURITY, "find-generic-password", "-w", "-s", KEYCHAIN_GMAIL, "-a", address],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Problem(say("gmail_keychain", config, reason=type(exc).__name__)) from None
    token = (done.stdout or "").strip()
    if done.returncode != 0 or not token:
        raise Problem(say("gmail_keychain", config, reason=f"security {done.returncode}"))
    return token


def keychain_delete_gmail(address: str, config: dict | None = None) -> bool:
    try:
        done = subprocess.run(
            [SECURITY, "delete-generic-password", "-s", KEYCHAIN_GMAIL, "-a", address],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Problem(say("gmail_keychain", config, reason=type(exc).__name__)) from None
    return done.returncode == 0


GMAIL_RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED"}


def _google_error_reason(exc) -> str:
    """Google's short error code (e.g. 'insufficientPermissions', 'accessNotConfigured', 'invalid_grant').

    Only a code made of letters and underscores is kept, so no message text or account data ever
    reaches the screen or the log.
    """
    try:
        payload = json.loads(exc.read().decode("utf-8") or "{}")
    except Exception:
        return ""
    err = payload.get("error") if isinstance(payload, dict) else None
    found = []
    if isinstance(err, str):
        found.append(err)
    elif isinstance(err, dict):
        for item in err.get("errors") or []:
            if isinstance(item, dict):
                found.append(item.get("reason"))
        for item in err.get("details") or []:
            if isinstance(item, dict):
                found.append(item.get("reason"))
        found.append(err.get("status"))
    for code in found:
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z_]{1,48}", code):
            return code
    return ""


def _endpoint_name(url: str) -> str:
    """Which call failed, without ids: 'token', 'profile', 'messages', 'history' or 'labels'."""
    path = urllib.parse.urlsplit(url).path
    if "/users/me/" not in path:
        return "token" if path.endswith("/token") else ""
    part = path.split("/users/me/", 1)[1].split("/", 1)[0]
    return part if re.fullmatch(r"[a-z]{1,20}", part) else ""


def _http_json(url: str, *, headers: dict | None = None, form: dict | None = None,
               config: dict | None = None, allow_404: bool = False) -> dict | None:
    req_headers = dict(headers or {})
    data = None
    method = "GET"
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        req_headers["Content-Type"] = "application/x-www-form-urlencoded"
        method = "POST"
    for attempt in range(GMAIL_RETRIES + 1):
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and allow_404:
                return None
            why = _google_error_reason(exc)
            limited = exc.code == 429 or (exc.code == 403 and why in GMAIL_RATE_REASONS)
            retry = limited or exc.code in (500, 502, 503, 504)
            if retry and attempt < GMAIL_RETRIES:
                # A rate limit needs a longer rest than a server hiccup: 5, 10, 20, 40 seconds.
                delay = GMAIL_BACKOFF * (5 if limited else 1) * (2 ** attempt)
                if delay > 0 and exc.headers:
                    ra = exc.headers.get("Retry-After")
                    if ra and ra.strip().isdigit():
                        delay = max(delay, min(float(ra.strip()), 60.0))
                if delay > 0:
                    time.sleep(delay)
                continue
            detail = " ".join(x for x in (f"HTTP {exc.code}", _endpoint_name(url), why) if x)
            raise (RateLimited if limited else Problem)(say("gmail_api", config, reason=detail)) from None
        except urllib.error.URLError as exc:
            if attempt < GMAIL_RETRIES:
                delay = GMAIL_BACKOFF * (2 ** attempt)
                if delay > 0:
                    time.sleep(delay)
                continue
            raise Problem(say("gmail_api", config, reason=type(exc.reason).__name__)) from None
        except (OSError, ValueError) as exc:
            raise Problem(say("gmail_api", config, reason=type(exc).__name__)) from None
    raise Problem(say("gmail_api", config, reason="retries"))


def _exchange_oauth_code(client: dict, code: str, redirect_uri: str, verifier: str,
                         config: dict | None = None) -> dict:
    form = {
        "code": code,
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }
    if client.get("client_secret"):
        form["client_secret"] = client["client_secret"]
    tokens = _http_json(client["token_uri"], form=form, config=config) or {}
    if not tokens.get("refresh_token") or not tokens.get("access_token"):
        raise Problem(say("gmail_no_token", config))
    return tokens


def _refresh_access_token(client: dict, refresh_token: str, config: dict | None = None) -> str:
    form = {
        "refresh_token": refresh_token,
        "client_id": client["client_id"],
        "grant_type": "refresh_token",
    }
    if client.get("client_secret"):
        form["client_secret"] = client["client_secret"]
    tokens = _http_json(client["token_uri"], form=form, config=config) or {}
    access = (tokens.get("access_token") or "").strip()
    if not access:
        raise Problem(say("gmail_api", config, reason="access_token"))
    return access


def gmail_login(client_path: Path | None, since: str | None = None, config: dict | None = None,
                open_browser=None) -> str:
    chosen_since = _validate_since(since, config)
    client = load_google_client(client_path, config)
    verifier, challenge = pkce_pair()
    expected_state = secrets.token_urlsafe(24)
    received: dict = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # never print ?code=... to stderr or log
            pass

        def do_GET(self):
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if "code" not in qs and "error" not in qs:
                self.send_response(404)
                self.end_headers()
                return
            received["qs"] = qs
            ok = "code" in qs and qs.get("state", [None])[0] == expected_state
            body = say("gmail_browser_ok" if ok else "gmail_browser_err", config).encode("utf-8")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    try:
        port = srv.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}"
        params = {
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": GMAIL_SCOPE,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
            "state": expected_state,
        }
        sep = "&" if "?" in client["auth_uri"] else "?"
        auth_url = client["auth_uri"] + sep + urllib.parse.urlencode(params)
        print(say("gmail_waiting", config))
        (open_browser or _open_browser)(auth_url)
        deadline = time.monotonic() + GMAIL_LOGIN_TIMEOUT
        while "qs" not in received:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Problem(say("gmail_timeout", config))
            srv.timeout = min(remaining, 5.0)
            srv.handle_request()
    finally:
        srv.server_close()

    qs = received["qs"]
    if "error" in qs:
        raise Problem(say("gmail_denied", config, reason=str(qs["error"][0])[:60]))
    if qs.get("state", [None])[0] != expected_state or not qs.get("code"):
        raise Problem(say("gmail_denied", config, reason="state"))

    tokens = _exchange_oauth_code(client, qs["code"][0], redirect_uri, verifier, config)
    auth_header = {"Authorization": "Bearer " + tokens["access_token"]}
    profile = _http_json(f"{GMAIL_API}/profile", headers=auth_header, config=config) or {}
    address = (profile.get("emailAddress") or "").strip().lower()
    if not address or "@" not in address:
        raise Problem(say("gmail_no_profile", config))

    keychain_set_gmail(address, tokens["refresh_token"], config)
    state = load_gmail_state()
    prev = state["accounts"].get(address)
    if since is not None or not isinstance(prev, dict):
        state["accounts"][address] = {"since": chosen_since, "history_id": None, "last_date": None}
    else:
        prev.setdefault("since", chosen_since)
        state["accounts"][address] = prev
    write_private(GMAIL_STATE, json.dumps(state, indent=2))

    if CONF.is_file():
        cfg = load_config()
        if isinstance(cfg.get("sources"), list) and "gmail" not in cfg["sources"]:
            cfg["sources"].append("gmail")
            write_private(CONF, json.dumps(cfg, indent=2))

    effective_since = state["accounts"][address]["since"]
    print(say("gmail_logged_in", config, accounts=len(state["accounts"]), since=effective_since))
    log(f"gmail login: {len(state['accounts'])} conta(s)")
    return address


def gmail_logout(address: str, config: dict | None = None) -> None:
    norm = address.strip().lower()
    deleted_key = keychain_delete_gmail(norm, config)
    state = load_gmail_state()
    existed = norm in state["accounts"]
    if existed:
        del state["accounts"][norm]
        write_private(GMAIL_STATE, json.dumps(state, indent=2))
    if not existed and not deleted_key:
        raise Problem(say("gmail_not_found", config))
    print(say("gmail_logged_out", config, accounts=len(state["accounts"])))
    log(f"gmail logout: {len(state['accounts'])} conta(s)")


def trim_attachments(raw: bytes, limit: int = ATTACHMENT_MAX) -> bytes:
    """Replace attachment payloads larger than `limit` bytes with an empty body, keeping MIME headers."""
    if len(raw) <= limit:
        return raw
    try:
        msg = email.message_from_bytes(raw)
    except Exception:
        return raw
    changed = False
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        try:
            filename = part.get_filename()
        except Exception:
            filename = None
        disposition = str(part.get("Content-Disposition") or "").lower()
        if not (filename or "attachment" in disposition or not ctype.startswith("text/")):
            continue
        try:
            decoded = part.get_payload(decode=True)
        except Exception:
            decoded = None
        if decoded is not None:
            size = len(decoded)
        else:
            payload = part.get_payload()
            size = len(payload) if isinstance(payload, (bytes, str)) else 0
        if size > limit:
            part.set_payload("")
            changed = True
    if not changed:
        return raw
    try:
        return msg.as_bytes()
    except Exception:
        return raw


def _decimal_id(value: str | None) -> str:
    s = (value or "").strip()
    if not s:
        return "0"
    try:
        return str(int(s, 16))
    except ValueError:
        digits = "".join(c for c in s if c.isdigit())
        return digits or "0"


def _encode_takeout_labels(label_ids: list, user_labels: dict) -> str:
    out = []
    seen = set()
    for lid in label_ids:
        if not isinstance(lid, str) or not lid:
            continue
        name = TAKEOUT_LABELS.get(lid) or user_labels.get(lid) or TAKEOUT_LABELS.get(lid.upper()) or lid
        clean = name.replace("\r", " ").replace("\n", " ").replace(",", ";").strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        try:
            clean.encode("ascii")
            out.append(clean)
        except UnicodeEncodeError:
            out.append(Header(clean, "utf-8").encode())
    return ",".join(out)


def format_mbox_entry(item: dict, raw_bytes: bytes, user_labels: dict,
                      attachment_limit: int = ATTACHMENT_MAX) -> tuple[bytes, int]:
    """Wrap one Gmail raw message as a Takeout mbox entry -> (entry_bytes, internal_ts)."""
    gm_msgid = _decimal_id(str(item.get("id") or ""))
    gm_thrid = _decimal_id(str(item.get("threadId") or item.get("id") or ""))
    try:
        internal_ms = int(item.get("internalDate") or 0)
    except (TypeError, ValueError):
        internal_ms = 0
    internal_ts = internal_ms // 1000 if internal_ms > 0 else int(time.time())
    dt = datetime.fromtimestamp(internal_ts, tz=timezone.utc)
    from_line = (
        f"From {gm_msgid}@xxx {_DAYS[dt.weekday()]} {_MONTHS[dt.month - 1]} {dt.day:02d} "
        f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d} +0000 {dt.year:04d}\n"
    ).encode("ascii")

    trimmed = trim_attachments(raw_bytes, attachment_limit)
    body_safe = re.sub(rb"(?m)^From (\d+@xxx )", rb">From \1", trimmed)
    if not body_safe.endswith(b"\n"):
        body_safe += b"\n"

    headers = [f"X-GM-THRID: {gm_thrid}\n".encode("ascii")]
    labels_header = _encode_takeout_labels(item.get("labelIds") or [], user_labels)
    if labels_header:
        headers.append(f"X-Gmail-Labels: {labels_header}\n".encode("ascii"))
    return from_line + b"".join(headers) + body_safe + b"\n", internal_ts


def _list_messages_after(auth_header: dict, since_date: str, config: dict | None = None) -> tuple[list[str], str | None]:
    """List message ids matching `after:YYYY/MM/DD` (oldest first) and the profile's historyId."""
    profile = _http_json(f"{GMAIL_API}/profile", headers=auth_header, config=config) or {}
    history_id = str(profile["historyId"]) if profile.get("historyId") is not None else None
    query = "after:" + since_date.replace("-", "/")
    ids: list[str] = []
    seen = set()
    page_token = None
    while True:
        params = {"q": query, "maxResults": "500"}
        if page_token:
            params["pageToken"] = page_token
        page = _http_json(f"{GMAIL_API}/messages?" + urllib.parse.urlencode(params),
                          headers=auth_header, config=config) or {}
        for m in page.get("messages") or []:
            mid = m.get("id") if isinstance(m, dict) else None
            if mid and mid not in seen:
                seen.add(mid)
                ids.append(str(mid))
        page_token = page.get("nextPageToken")
        if not page_token:
            break
    ids.reverse()  # fetch oldest first so multi-run backfills advance chronologically
    return ids, history_id


def _list_history_added(auth_header: dict, start_history_id: str,
                        config: dict | None = None) -> tuple[list[str], str] | None:
    """List messageIds added since `start_history_id` -> (ids, latest_history_id), or None on HTTP 404."""
    ids: list[str] = []
    seen = set()
    latest = str(start_history_id)
    page_token = None
    while True:
        params = {"startHistoryId": start_history_id, "historyTypes": "messageAdded", "maxResults": "500"}
        if page_token:
            params["pageToken"] = page_token
        page = _http_json(f"{GMAIL_API}/history?" + urllib.parse.urlencode(params),
                          headers=auth_header, config=config, allow_404=True)
        if page is None:
            return None
        if page.get("historyId") is not None:
            latest = str(page["historyId"])
        for record in page.get("history") or []:
            for added in (record.get("messagesAdded") or []) if isinstance(record, dict) else []:
                msg = added.get("message") if isinstance(added, dict) else None
                mid = msg.get("id") if isinstance(msg, dict) else None
                if mid and mid not in seen:
                    seen.add(mid)
                    ids.append(str(mid))
        page_token = page.get("nextPageToken")
        if not page_token:
            break
    return ids, latest


def _fallback_since(acct_state: dict) -> str:
    base = acct_state.get("last_date") or acct_state.get("since")
    if isinstance(base, str):
        try:
            d = date.fromisoformat(base) - timedelta(days=1)
            return d.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")


def _max_history_id(*values: str | None) -> str | None:
    best_str = None
    best_int = -1
    for v in values:
        if not v:
            continue
        s = str(v).strip()
        if not s:
            continue
        if s.isdigit():
            n = int(s)
            if n > best_int:
                best_int = n
                best_str = s
        elif best_str is None:
            best_str = s
    return best_str


def _unique_mbox_path(folder: Path, stamp: str) -> Path:
    candidate = folder / f"{stamp}.mbox"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stamp}_{n:03d}.mbox"
        n += 1
    return candidate


def gmail(out: Path, config: dict | None = None, *, checkpoints: dict | None = None,
          created_files: list | None = None) -> dict | None:
    state = load_gmail_state()
    accounts = state["accounts"]
    if not accounts:
        return None
    client = load_google_client(None, config)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    total_messages = 0
    limited_accounts = 0
    local_files: list[Path] = []
    local_checkpoints: dict[str, dict] = {}
    try:
        for address in sorted(accounts):
            acct = accounts[address] if isinstance(accounts[address], dict) else {}
            refresh = keychain_get_gmail(address, config)
            access = _refresh_access_token(client, refresh, config)
            auth_header = {"Authorization": "Bearer " + access}

            labels_resp = _http_json(f"{GMAIL_API}/labels", headers=auth_header, config=config) or {}
            user_labels = {
                str(lbl["id"]): str(lbl["name"])
                for lbl in (labels_resp.get("labels") or [])
                if isinstance(lbl, dict) and lbl.get("id") and lbl.get("name")
            }

            pending = acct.get("pending_ids")
            if isinstance(pending, list) and pending:
                all_ids = [str(x) for x in pending if x]
                target_history_id = acct.get("target_history_id") or acct.get("history_id")
            elif acct.get("history_id"):
                hist = _list_history_added(auth_header, str(acct["history_id"]), config)
                if hist is None:  # HTTP 404: historyId expired -> fall back to last_date - 1 day
                    all_ids, target_history_id = _list_messages_after(auth_header, _fallback_since(acct), config)
                else:
                    all_ids, target_history_id = hist
            else:
                since_date = acct.get("since") or _validate_since(None, config)
                all_ids, target_history_id = _list_messages_after(auth_header, since_date, config)

            batch_ids = all_ids[:GMAIL_CAP]
            remaining_ids = all_ids[GMAIL_CAP:]

            chunks: list[bytes] = []
            max_ts = 0
            max_msg_hist: str | None = None
            for idx, mid in enumerate(batch_ids):
                if idx > 0 and GMAIL_PAUSE > 0:
                    time.sleep(GMAIL_PAUSE)
                encoded_mid = urllib.parse.quote(mid, safe="")
                try:
                    item = _http_json(f"{GMAIL_API}/messages/{encoded_mid}?format=raw",
                                      headers=auth_header, config=config, allow_404=True)
                except RateLimited:
                    # Keep what we already have; the rest waits for the next run.
                    remaining_ids = batch_ids[idx:] + remaining_ids
                    limited_accounts += 1
                    break
                if item is None:  # deleted between list and get
                    continue
                raw_b64 = item.get("raw")
                if not isinstance(raw_b64, str) or not raw_b64:
                    continue
                padded = raw_b64 + "=" * (-len(raw_b64) % 4)
                raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
                entry, internal_ts = format_mbox_entry(item, raw_bytes, user_labels)
                chunks.append(entry)
                if internal_ts > max_ts:
                    max_ts = internal_ts
                if item.get("historyId") is not None:
                    max_msg_hist = _max_history_id(max_msg_hist, str(item["historyId"]))

            if chunks:
                folder = out / "gmail" / account_slug(address)
                folder.mkdir(parents=True, exist_ok=True)
                target = _unique_mbox_path(folder, stamp)
                tmp = target.with_name(target.name + ".tmp")
                tmp.write_bytes(b"".join(chunks))
                os.replace(tmp, target)
                local_files.append(target)
                total_messages += len(chunks)

            prev_date = acct.get("last_date") if isinstance(acct.get("last_date"), str) else None
            if max_ts > 0:
                batch_date = datetime.fromtimestamp(max_ts, tz=timezone.utc).strftime("%Y-%m-%d")
                last_date = max(prev_date, batch_date) if prev_date else batch_date
            else:
                last_date = prev_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")

            next_acct = {"since": acct.get("since") or _validate_since(None, config), "last_date": last_date}
            if remaining_ids:
                next_acct["history_id"] = acct.get("history_id")
                next_acct["pending_ids"] = remaining_ids
                next_acct["target_history_id"] = _max_history_id(target_history_id, max_msg_hist)
            else:
                next_acct["history_id"] = _max_history_id(acct.get("history_id"), target_history_id, max_msg_hist)
            local_checkpoints[address] = next_acct
    except BaseException:
        for path in local_files:
            try:
                path.unlink()
            except OSError:
                pass
        raise

    if created_files is not None:
        created_files.extend(local_files)
    if checkpoints is not None:
        checkpoints.update(local_checkpoints)
    result = {"ok": True, "accounts": len(accounts), "messages": total_messages}
    if limited_accounts:
        result["limited"] = limited_accounts
    return result


# --- sending --------------------------------------------------------------------------------


def _ssh(config: dict) -> str:
    # Only the relay key, never your usual one or the agent's: the server must see the key it
    # restricted to writing into one folder.
    return (f"ssh -i {shlex.quote(str(KEY))} -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes"
            " -o ServerAliveInterval=30 -o ConnectTimeout=20")


def _rsync() -> str:
    for path in ("/opt/homebrew/bin/rsync", "/usr/local/bin/rsync"):
        if os.access(path, os.X_OK):
            return path
    return "rsync"


def send(config: dict, out: Path, manifest: dict) -> None:
    host = config["host"]
    base = [_rsync(), "-rtz", "-e", _ssh(config)]
    done = subprocess.run(base + ["--exclude", "pronto.json", f"{out}/", f"{host}:"],
                          capture_output=True, text=True, timeout=3 * 3600)
    if done.returncode != 0:
        raise Problem(say("send_failed", config, host=host, reason=(done.stderr or "").strip()[-120:]))
    (out / "pronto.json").write_text(json.dumps(manifest))
    done = subprocess.run(base + [str(out / "pronto.json"), f"{host}:pronto.json"],
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        raise Problem(say("send_failed", config, host=host, reason=(done.stderr or "").strip()[-120:]))


def forget_conversations(out: Path) -> None:
    """Delete the readable copies of the conversations: each run makes new ones, and rsync compares
    with what the server already has, so keeping them here only leaves them within any program's reach."""
    for folder, pattern in (("whatsapp", "*.sqlite*"), ("signal", "signal-desktop.sqlite*")):
        for path in (out / folder).glob(pattern):
            path.unlink(missing_ok=True)


def collect(config: dict, out: Path = OUT, *, checkpoints: dict | None = None,
            created_files: list | None = None) -> dict:
    """Read every source turned on; one that fails does not stop the others."""
    manifest = {"version": VERSION, "sent_at": int(time.time()), "sources": {}, "errors": {}}
    readers = {
        "whatsapp": whatsapp,
        "signal": signal,
        "gmail": lambda dst, config=None: gmail(dst, config=config, checkpoints=checkpoints,
                                                created_files=created_files),
    }
    chosen = list(config.get("sources") or SOURCES)
    if "gmail" not in chosen and load_gmail_state()["accounts"]:
        chosen.append("gmail")
    for name in chosen:
        if name not in readers:
            continue
        try:
            result = readers[name](out, config=config)
            if result is not None:
                manifest["sources"][name] = result
        except Problem as exc:
            manifest["errors"][name] = str(exc)[:200]
            print(exc)
        except Exception as exc:  # a broken database: say which kind, never its content
            manifest["errors"][name] = type(exc).__name__
            print(f"{name}: {type(exc).__name__}")
    return manifest


def run(config: dict) -> int:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    lock = (CONF_DIR / "run.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(say("busy", config))
        return 0
    created_files: list[Path] = []
    try:
        checkpoints: dict[str, dict] = {}
        manifest = collect(config, OUT, checkpoints=checkpoints, created_files=created_files)
        for name, info in manifest["sources"].items():
            print(say(OK_KEYS[name], config, **{k: v for k, v in info.items() if k != "ok"}))
            if info.get("limited"):
                print(say("gmail_limited", config))
        parts = sorted(manifest["sources"])
        if not parts:
            print(say("nothing", config))
            log("nada para enviar; erros: " + ", ".join(sorted(manifest["errors"])))
            return 1
        try:
            send(config, OUT, manifest)
        except BaseException:
            for path in created_files:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
        if checkpoints:
            save_gmail_checkpoints(checkpoints)
        print(say("sent", config, host=config["host"], parts=", ".join(parts)))
        log("enviado: " + ", ".join(f"{n} {manifest['sources'][n].get('messages', 0)} msgs" for n in parts)
            + ("; erros: " + ", ".join(sorted(manifest["errors"])) if manifest["errors"] else ""))
        return 0
    except Problem as exc:
        print(exc)
        log(str(exc)[:200])
        return 1
    finally:
        forget_conversations(OUT)
        lock.close()


# --- install --------------------------------------------------------------------------------


def authorized_line(public_key: str, dest: str, rrsync: str) -> str:
    return f'command="{rrsync} -wo {dest}",restrict {public_key.strip()}'


def install(host: str, dest: str, rrsync: str, hours: float, sources: list, language: str | None) -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONF_DIR, 0o700)
    config = {"host": host, "dest": dest, "every_hours": hours, "sources": sources,
              "lang": language or lang()}
    if not KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "contacts-relay", "-f", str(KEY)], check=True)
    line = authorized_line(KEY.with_suffix(".pub").read_text(), dest, rrsync)
    # Once, with your usual ssh access: authorize the relay key, restricted to writing into dest.
    remote = ('umask 077; mkdir -p ~/.ssh "$1"; f=~/.ssh/authorized_keys; touch "$f"; IFS= read -r line; '
              'grep -qxF "$line" "$f" || printf "%s\\n" "$line" >> "$f"')
    subprocess.run(["ssh", host, f"sh -c {shlex.quote(remote)} relay {shlex.quote(dest)}"],
                   input=line + "\n", text=True, check=True)
    print(say("key_added", config, host=host, dest=dest))
    shutil.copy2(__file__, SCRIPT)
    CONF.write_text(json.dumps(config, indent=2))
    plist = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(SCRIPT), "run"],
        "StartInterval": int(hours * 3600),
        "RunAtLoad": True,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
        "ProcessType": "Background",
        "LowPriorityIO": True,
    }
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    with PLIST.open("wb") as f:
        plistlib.dump(plist, f)
    subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=False)
    print(say("installed", config, hours=hours, log=LOG))
    print(say("first_run", config, script=SCRIPT))


def build_app(target: Path, source: Path = APP_SOURCE) -> None:
    """Compile and sign the copy app into `target` (a .app folder)."""
    code = target / "Contents" / "MacOS" / "saudade-sync"
    code.parent.mkdir(parents=True)
    with (target / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump({
            "CFBundleIdentifier": APP_ID, "CFBundleName": "Saudade Sync",
            "CFBundleExecutable": code.name, "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1",
            "LSBackgroundOnly": True,
            "SaudadeSource": hashlib.sha256(source.read_bytes()).hexdigest(),
        }, f)
    for command in (["/usr/bin/clang", "-O2", "-Wall", "-o", str(code), str(source), "-lsqlite3"],
                    # Hardened runtime: no injected library, no debugger. Ad hoc: macOS ties the
                    # permission to this exact binary.
                    ["/usr/bin/codesign", "--force", "--sign", "-", "--options", "runtime", "--identifier", APP_ID, str(target)],
                    ["/usr/bin/codesign", "--verify", "--strict", str(target)]):
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=300)


def app_is_current() -> bool:
    try:
        with (APP / "Contents" / "Info.plist").open("rb") as f:
            built = plistlib.load(f).get("SaudadeSource")
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(APP)], check=True, capture_output=True, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return built == hashlib.sha256(APP_SOURCE.read_bytes()).hexdigest()


def whatsapp_app(config: dict) -> int:
    """Install the copy app and open the screen where it gets its permission. An app already up to
    date is left alone: a new build is a new binary to macOS, and would need the permission again."""
    if sys.platform != "darwin":
        print(say("app_only_mac", config))
        return 1
    if APP_SOURCE.is_file() and not app_is_current():
        with tempfile.TemporaryDirectory(prefix="saudade-app-") as tmp:
            fresh = Path(tmp) / APP.name
            try:
                build_app(fresh)
            except (OSError, subprocess.SubprocessError) as exc:
                reason = (getattr(exc, "stderr", None) or type(exc).__name__).strip().splitlines()[-1][:120]
                print(say("app_tools", config, reason=reason))
                return 1
            APP.parent.mkdir(parents=True, exist_ok=True)
            if APP.exists():
                shutil.rmtree(APP)
            shutil.move(str(fresh), str(APP))
            if OLD_APP.exists():
                shutil.rmtree(OLD_APP)
        print(say("app_ready", config, app=APP, script=SCRIPT))
    elif APP.exists():
        print(say("app_same", config))
    else:
        print(say("app_tools", config, reason=APP_SOURCE.name))
        return 1
    if SCRIPT.exists() and SCRIPT.resolve() != Path(__file__).resolve():
        shutil.copy2(__file__, SCRIPT)        # the scheduled copy must know the app exists
    subprocess.run([OPEN, "-R", str(APP)], check=False)
    subprocess.run([OPEN, "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"], check=False)
    return 0


def uninstall(config: dict) -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    for app in (APP, OLD_APP):
        if app.exists():
            shutil.rmtree(app)
    print(say("uninstalled", config, host=config.get("host", "?")))


def check(config: dict) -> int:
    """What can be read here, counts only, without sending anything."""
    problems = 0
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    with (CONF_DIR / "run.lock").open("w") as lock:     # the copy app writes where a run sends from
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(say("busy", config))
            return 0
        with tempfile.TemporaryDirectory(prefix="contacts-relay-check-") as tmp:
            manifest = collect(config or {"sources": list(SOURCES)}, Path(tmp))
    for name, info in manifest["sources"].items():
        print(say(OK_KEYS[name], config, **{k: v for k, v in info.items() if k != "ok"}))
    problems += len(manifest["errors"])
    return 1 if problems else 0


def update(config: dict) -> bool:
    """Put this file in place of the copy the schedule runs. True when the copy changed."""
    here = Path(__file__).resolve()
    if SCRIPT.exists() and (SCRIPT.resolve() == here or SCRIPT.read_bytes() == here.read_bytes()):
        print(say("update_same", config))
        return False
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    fresh = SCRIPT.with_name(SCRIPT.name + ".new")
    shutil.copy2(here, fresh)
    os.replace(fresh, SCRIPT)
    print(say("updated", config))
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mac_relay.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install")
    i.add_argument("--host", required=True, help="user@host of the machine running Saudade")
    i.add_argument("--dest", required=True, help="absolute path of its sources/relay folder")
    i.add_argument("--rrsync", default="/usr/bin/rrsync", help="rrsync's path on that machine")
    i.add_argument("--every-hours", type=float, default=4)
    i.add_argument("--sources", default=",".join(SOURCES), help="whatsapp,signal,gmail")
    i.add_argument("--lang", choices=("pt", "en"), default=None)
    gl = sub.add_parser("gmail-login")
    gl.add_argument("--client", type=Path, default=None, help="path to Google OAuth Desktop client JSON")
    gl.add_argument("--since", default=None, help="first sync start date (YYYY-MM-DD; default: 30 days back)")
    gl.add_argument("--lang", choices=("pt", "en"), default=None)
    go = sub.add_parser("gmail-logout")
    go.add_argument("address", help="Gmail address to remove from Keychain and relay")
    go.add_argument("--lang", choices=("pt", "en"), default=None)
    sub.add_parser("whatsapp-app")
    sub.add_parser("run")
    sub.add_parser("update")
    sub.add_parser("check")
    sub.add_parser("uninstall")
    args = ap.parse_args(argv)
    if args.cmd == "install":
        sources = [s for s in args.sources.split(",") if s in SOURCES]
        install(args.host, args.dest, args.rrsync, args.every_hours, sources, args.lang)
        return 0
    config = load_config()
    if getattr(args, "lang", None):
        config = {**config, "lang": args.lang}
    if args.cmd == "gmail-login":
        try:
            gmail_login(args.client, args.since, config)
            return 0
        except Problem as exc:
            print(exc)
            log(str(exc)[:200])
            return 1
    if args.cmd == "gmail-logout":
        try:
            gmail_logout(args.address, config)
            return 0
        except Problem as exc:
            print(exc)
            log(str(exc)[:200])
            return 1
    if args.cmd == "check":
        return check(config)
    if args.cmd == "whatsapp-app":
        return whatsapp_app(config)
    if not config.get("host"):
        print(say("not_installed", config))
        return 1
    if args.cmd == "update":
        update(config)
        return run(config)
    if args.cmd == "run":
        return run(config)
    uninstall(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
