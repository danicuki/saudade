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
  Voice messages     off until you turn it on (`voice on`): the audio of the voice messages of
                     both apps goes too, and only that (no picture, video or other file), so
                     that Saudade can turn it into text there. A file goes once: what was
                     delivered is written down here (numbers and file names, no content) and
                     the copies made for sending are deleted.
  Gmail              optional OAuth 2.0 read-only login (gmail.readonly); refresh tokens stay in
                     your Keychain and new messages are sent as Takeout-style incremental mboxes.

  python3 mac_relay.py install --host USER@HOST --dest /path/to/sources/relay
  python3 mac_relay.py whatsapp-app   the small app that copies WhatsApp's files, so Full Disk
                                      Access goes to it alone and never to Python
  python3 mac_relay.py gmail-login --client /path/to/client.json [--since YYYY-MM-DD]
  python3 mac_relay.py gmail-logout ADDRESS
  python3 mac_relay.py voice [on|off|again]   send the audio of voice messages too, stop, or
                                   send again what already went (a server that started over)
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
import hmac
import http.client
import json
import os
import plistlib
import re
import secrets
import shlex
import shutil
import sqlite3
import stat
import struct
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
# Voice messages: the kinds of audio file Saudade keeps, the largest one it takes (both as in
# its voice.py and in whatsapp_copy.c), and the list of what the copy app need not copy again.
VOICE_KINDS = ("opus", "ogg", "oga", "m4a", "mp4", "aac", "mp3", "amr", "wav", "caf")
VOICE_MAX = 50 * 1024 * 1024
VOICE_DEPTH = 16
WA_SENT = "voice-sent.txt"
APP_VOICE_FLAG = "-DSAUDADE_VOICE=1"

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
        "wa_voice": "WhatsApp: {files:,} áudios de mensagens de voz nesta remessa ({mb:,} MB).",
        "wa_voice_here_on": "WhatsApp: {files:,} mensagens de voz têm o áudio neste Mac (cerca de {mb:,} MB); "
                            "os que ainda não foram vão na próxima remessa.",
        "wa_voice_here_off": "WhatsApp: {files:,} mensagens de voz têm o áudio neste Mac (cerca de {mb:,} MB); "
                             "o envio dos áudios está desligado (para ligar: python3 {script} voice on).",
        "wa_voice_app": "WhatsApp: o envio dos áudios está ligado, mas o Saudade Sync instalado ainda não os copia.\n"
                        "  Na pasta do Saudade, refaça-o: python3 relay/mac_relay.py whatsapp-app\n"
                        "  (o macOS pede a permissão de novo, porque o app muda).",
        "signal_voice": "Signal: {files:,} mensagens de voz com áudio ({new:,} nesta remessa, {mb:,} MB).",
        "signal_voice_check": "Signal: {files:,} mensagens de voz com o áudio já enviado; "
                              "{new:,} vão na próxima remessa (cerca de {mb:,} MB).",
        "voice_on": "Envio dos áudios das mensagens de voz: ligado. Vai só o áudio delas (nem fotos, nem vídeos,\n"
                    "nem outros arquivos), uma vez cada um.\n"
                    "1. WhatsApp: na pasta do Saudade, refaça o Saudade Sync para ele copiar os áudios:\n"
                    "     python3 relay/mac_relay.py whatsapp-app\n"
                    "   (o macOS pede a permissão de novo, porque o app muda).\n"
                    "2. Para ver quantos são, sem enviar nada: python3 {script} check\n"
                    "3. Para enviar agora: python3 {script} run",
        "voice_off": "Envio dos áudios das mensagens de voz: desligado. O que já foi enviado continua lá.\n"
                     "Para o Saudade Sync deixar de copiá-los: python3 relay/mac_relay.py whatsapp-app",
        "voice_again": "Na próxima remessa os áudios das mensagens de voz vão todos de novo.",
        "voice_is_on": "O envio dos áudios das mensagens de voz está ligado.",
        "voice_is_off": "O envio dos áudios das mensagens de voz está desligado. Para ligar: python3 {script} voice on",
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
        "wa_voice": "WhatsApp: {files:,} voice message audio files in this delivery ({mb:,} MB).",
        "wa_voice_here_on": "WhatsApp: {files:,} voice messages have their audio on this Mac (about {mb:,} MB); "
                            "the ones not sent yet go with the next delivery.",
        "wa_voice_here_off": "WhatsApp: {files:,} voice messages have their audio on this Mac (about {mb:,} MB); "
                             "sending the audio is off (to turn it on: python3 {script} voice on).",
        "wa_voice_app": "WhatsApp: sending the audio is on, but the installed Saudade Sync does not copy it yet.\n"
                        "  In Saudade's folder, build it again: python3 relay/mac_relay.py whatsapp-app\n"
                        "  (macOS asks for the permission again, because the app changes).",
        "signal_voice": "Signal: {files:,} voice messages with audio ({new:,} in this delivery, {mb:,} MB).",
        "signal_voice_check": "Signal: {files:,} voice messages with their audio already sent; "
                              "{new:,} go with the next delivery (about {mb:,} MB).",
        "voice_on": "Sending the audio of voice messages: on. Only their audio goes (no pictures, videos or\n"
                    "other files), each file once.\n"
                    "1. WhatsApp: in Saudade's folder, build Saudade Sync again so that it copies the audio:\n"
                    "     python3 relay/mac_relay.py whatsapp-app\n"
                    "   (macOS asks for the permission again, because the app changes).\n"
                    "2. To see how many there are, without sending anything: python3 {script} check\n"
                    "3. To send now: python3 {script} run",
        "voice_off": "Sending the audio of voice messages: off. What was already sent stays there.\n"
                     "For Saudade Sync to stop copying it: python3 relay/mac_relay.py whatsapp-app",
        "voice_again": "With the next delivery the audio of every voice message goes again.",
        "voice_is_on": "Sending the audio of voice messages is on.",
        "voice_is_off": "Sending the audio of voice messages is off. To turn it on: python3 {script} voice on",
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
    voice = bool((config or {}).get("voice"))
    if folder == WHATSAPP and APP.exists():   # never read the container from here: Python has no permission
        copied = copy_with_app(config)
        try:
            chats, messages = _whatsapp_counts(copied)
            photos = sum(1 for _ in (copied / "Profile").iterdir()) if (copied / "Profile").is_dir() else 0
            if not voice:                     # an app built for voice, and voice turned off since: nothing goes
                forget_voice(copied)
            info = {"ok": True, "chats": chats, "messages": messages, "photos": photos, **_voice_counts(copied)}
        finally:
            if out != OUT:                    # `check` only counts
                forget_conversations(OUT)
                forget_voice(copied)
        return info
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
    photos = profile_photos(folder, out / "whatsapp" / "Profile")
    if voice:
        copy_voice_files(folder, out / "whatsapp")
    return {"ok": True, "chats": chats, "messages": messages, "photos": photos, **_voice_counts(out / "whatsapp")}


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


# --- Voice messages of WhatsApp -------------------------------------------------------------


def _whatsapp_voice_rows(folder: Path) -> list:
    """(media row, path inside Message/, size) of every voice message whose audio WhatsApp says it
    has on this computer, read from a copy of its database. A database without those columns
    (another version) has none."""
    con = sqlite3.connect(folder / "ChatStorage.sqlite")
    try:
        columns = {r[1] for r in con.execute("PRAGMA table_info(ZWAMEDIAITEM)")}
        size = "i.ZFILESIZE" if "ZFILESIZE" in columns else "NULL"
        return con.execute(f"SELECT i.Z_PK, i.ZMEDIALOCALPATH, {size} FROM ZWAMESSAGE m"
                           " JOIN ZWAMEDIAITEM i ON i.Z_PK = m.ZMEDIAITEM"
                           " WHERE m.ZMESSAGETYPE = 3 AND i.ZMEDIALOCALPATH IS NOT NULL").fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()


def _voice_steps(local_path) -> list | None:
    """A media path from WhatsApp's database as its steps inside Message/, or None when it is not
    a plain path to an audio file: the rules the copy app follows (whatsapp_copy.c)."""
    if not isinstance(local_path, str) or "\x00" in local_path:
        return None
    text = local_path.lstrip("/")
    if text.startswith("Message/"):
        text = text[len("Message/"):]
    steps = [step for step in text.split("/") if step]
    if not steps or len(steps) > VOICE_DEPTH or any(step.startswith(".") for step in steps):
        return None
    name, dot, kind = steps[-1].rpartition(".")
    return steps if dot and name and kind.lower() in VOICE_KINDS else None


def _staged_voice(folder: Path) -> list:
    """The audio files waiting in <folder>/Message to be sent."""
    root = folder / "Message"
    if not root.is_dir() or root.is_symlink():
        return []
    return sorted(path for path in root.rglob("*")
                  if not path.name.startswith(".") and not path.is_symlink() and path.is_file())


def _prune(folder: Path) -> None:
    """Remove the empty folders under `folder`, and `folder` itself when nothing is left."""
    if not folder.is_dir() or folder.is_symlink():
        return
    for path in sorted((p for p in folder.rglob("*") if p.is_dir() and not p.is_symlink()), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def forget_voice(folder: Path) -> None:
    """Delete the audio copied for sending. The list of what was delivered stays: it has no content."""
    for path in _staged_voice(folder):
        path.unlink(missing_ok=True)
    _prune(folder / "Message")


def _wa_sent(folder: Path) -> set:
    """What earlier deliveries took: (media row, size, date) of each file. Numbers only."""
    try:
        lines = (folder / WA_SENT).read_text().splitlines()
    except OSError:
        return set()
    out = set()
    for line in lines:
        parts = line.split()
        if len(parts) == 3 and all(part.isdigit() for part in parts):
            out.add((int(parts[0]), int(parts[1]), int(parts[2])))
    return out


def _voice_counts(folder: Path) -> dict:
    """Numbers for the report: how many voice messages have their audio on this computer (what the
    database says, with its size), and how many audio files wait here for this delivery."""
    known = [(steps, size) for _pk, path, size in _whatsapp_voice_rows(folder)
             if (steps := _voice_steps(path)) is not None]
    staged = _staged_voice(folder)
    out = {}
    if known:
        out["voice_here"] = len(known)
        out["voice_here_mb"] = round(sum(size for _steps, size in known if isinstance(size, int) and size > 0) / 1e6)
    if staged:
        out["voice_files"] = len(staged)
        out["voice_mb"] = round(sum(path.stat().st_size for path in staged) / 1e6)
    return out


def copy_voice_files(folder: Path, target: Path) -> None:
    """What the copy app does when built for voice, for a WhatsApp folder Python may read itself:
    the audio of the voice messages listed in the copy of the database in `target`, into
    target/Message, skipping what an earlier delivery took. Never through a link."""
    root = folder / "Message"
    try:
        real_root = root.resolve(strict=True)
    except OSError:
        return
    sent = _wa_sent(target)
    for pk, local_path, _size in _whatsapp_voice_rows(target):
        steps = _voice_steps(local_path)
        if steps is None:
            continue
        source = root.joinpath(*steps)
        try:
            found = source.lstat()
            if (not stat.S_ISREG(found.st_mode) or not 0 < found.st_size <= VOICE_MAX
                    or source.resolve().parent != real_root.joinpath(*steps[:-1])):
                continue
        except OSError:
            continue
        if (pk, found.st_size, int(found.st_mtime)) in sent:
            continue
        copy = target.joinpath("Message", *steps)
        try:
            have = copy.lstat()
            if stat.S_ISREG(have.st_mode) and have.st_size == found.st_size and int(have.st_mtime) == int(found.st_mtime):
                continue
        except OSError:
            pass
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copy)
        os.utime(copy, (int(found.st_mtime), int(found.st_mtime)))
        os.chmod(copy, 0o600)


def whatsapp_voice_delivered(folder: Path) -> None:
    """After a delivery: write down which audio files went, each as the media row it belongs to
    with its size and date, and delete the copies made for sending."""
    staged = _staged_voice(folder)
    if not staged:
        return
    rows: dict[str, list] = {}
    if (folder / "ChatStorage.sqlite").is_file():
        for pk, local_path, _size in _whatsapp_voice_rows(folder):
            steps = _voice_steps(local_path)
            if steps is not None:
                rows.setdefault("/".join(steps), []).append(pk)
    lines = []
    for path in staged:
        found = path.stat()
        lines += [f"{pk} {found.st_size} {int(found.st_mtime)}"
                  for pk in rows.get(path.relative_to(folder / "Message").as_posix(), [])]
    if lines:
        try:
            before = (folder / WA_SENT).read_text()
        except OSError:
            before = ""
        write_private(folder / WA_SENT, before + "\n".join(lines) + "\n")
    forget_voice(folder)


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
    if (config or {}).get("voice"):
        # Only with voice messages turned on, and only for them: where each audio file is and the
        # key Signal keeps it under. It stays in the private work folder, deleted at the end.
        queries["voice_files"] = ("SELECT messageId, path, localKey, size, plaintextHash FROM message_attachments"
                                  " WHERE attachmentType = 'attachment' AND editHistoryIndex = -1"
                                  " AND (flags & 1) = 1 AND contentType LIKE 'audio/%' AND path IS NOT NULL;")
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


def audio_kind(head: bytes) -> str | None:
    """The kind of audio a file is, by its first bytes (the same test Saudade makes on arrival):
    the name it is sent under ends with it. None for anything else."""
    if head[:4] == b"OggS":
        return "ogg"
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:5] == b"#!AMR":
        return "amr"
    if head[:4] == b"caff":
        return "caf"
    if head[:3] == b"ID3":
        return "mp3"
    if head[:4] == b"ADIF":
        return "aac"
    if len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0 and (head[1] & 0x18) != 0x08 and head[1] != 0xFF:
        return "mp3" if head[1] & 0x06 else "aac"     # an MPEG audio frame; layer 0 is AAC (ADTS)
    return None


# AES-256-CBC, to open Signal's attachments. Python's standard library has no AES: on a Mac the
# system's own library does it (CommonCrypto, called directly), and where that is not there the
# plain Python below does, slowly. A key never goes on a command line, where every program on the
# computer could read it while the command runs.

_AES: dict = {}


def _aes_tables() -> dict:
    """AES's lookup tables for decryption, worked out once from the definition (FIPS 197)."""
    if _AES:
        return _AES
    exp, log = [0] * 510, [0] * 256
    x = 1
    for i in range(255):                      # the powers of 3 run through every value but zero
        exp[i] = exp[i + 255] = x
        log[x] = i
        x ^= ((x << 1) ^ (0x11B if x & 0x80 else 0)) & 0xFF
    box, inv = [0] * 256, [0] * 256
    for a in range(256):
        b = exp[255 - log[a]] if a else 0     # the inverse in the field, then the fixed mix of bits
        y = b
        for _ in range(4):
            b = ((b << 1) | (b >> 7)) & 0xFF
            y ^= b
        box[a] = y ^ 0x63
        inv[y ^ 0x63] = a

    def times(a: int, b: int) -> int:
        return exp[log[a] + log[b]] if a and b else 0

    td0 = [(times(v, 14) << 24) | (times(v, 9) << 16) | (times(v, 13) << 8) | times(v, 11) for v in inv]
    _AES.update(box=box, inv=inv, td=[td0] + [[((w >> n) | (w << (32 - n))) & 0xFFFFFFFF for w in td0] for n in (8, 16, 24)])
    return _AES


def _aes256_cbc_plain_python(key: bytes, iv: bytes, data: bytes) -> bytes:
    tables = _aes_tables()
    box, inv = tables["box"], tables["inv"]
    td0, td1, td2, td3 = tables["td"]

    def sub(w: int) -> int:
        return (box[w >> 24] << 24) | (box[(w >> 16) & 255] << 16) | (box[(w >> 8) & 255] << 8) | box[w & 255]

    words = list(struct.unpack(">8I", key))
    rcon = 1
    for i in range(8, 60):
        w = words[i - 1]
        if i % 8 == 0:
            w = sub(((w << 8) | (w >> 24)) & 0xFFFFFFFF) ^ (rcon << 24)
            rcon = ((rcon << 1) ^ (0x11B if rcon & 0x80 else 0)) & 0xFF
        elif i % 8 == 4:
            w = sub(w)
        words.append(words[i - 8] ^ w)
    dk = []                                    # the round keys in the order decryption uses them
    for r in range(15):
        four = words[4 * (14 - r):4 * (14 - r) + 4]
        if 0 < r < 14:
            four = [td0[box[w >> 24]] ^ td1[box[(w >> 16) & 255]] ^ td2[box[(w >> 8) & 255]] ^ td3[box[w & 255]]
                    for w in four]
        dk.extend(four)
    k0, k1, k2, k3 = dk[:4]
    middle = [tuple(dk[4 * r:4 * r + 4]) for r in range(1, 14)]
    e0, e1, e2, e3 = dk[56:]
    p0, p1, p2, p3 = struct.unpack(">4I", iv)
    done = []
    for start in range(0, len(data), 65536):   # a piece at a time: a large file never becomes a huge list
        piece = data[start:start + 65536]
        n = len(piece) // 4
        cipher = struct.unpack(f">{n}I", piece)
        out = [0] * n
        for at in range(0, n, 4):
            c0, c1, c2, c3 = cipher[at:at + 4]
            s0, s1, s2, s3 = c0 ^ k0, c1 ^ k1, c2 ^ k2, c3 ^ k3
            for r0, r1, r2, r3 in middle:
                s0, s1, s2, s3 = (
                    td0[s0 >> 24] ^ td1[(s3 >> 16) & 255] ^ td2[(s2 >> 8) & 255] ^ td3[s1 & 255] ^ r0,
                    td0[s1 >> 24] ^ td1[(s0 >> 16) & 255] ^ td2[(s3 >> 8) & 255] ^ td3[s2 & 255] ^ r1,
                    td0[s2 >> 24] ^ td1[(s1 >> 16) & 255] ^ td2[(s0 >> 8) & 255] ^ td3[s3 & 255] ^ r2,
                    td0[s3 >> 24] ^ td1[(s2 >> 16) & 255] ^ td2[(s1 >> 8) & 255] ^ td3[s0 & 255] ^ r3)
            out[at] = ((inv[s0 >> 24] << 24) | (inv[(s3 >> 16) & 255] << 16) | (inv[(s2 >> 8) & 255] << 8) | inv[s1 & 255]) ^ e0 ^ p0
            out[at + 1] = ((inv[s1 >> 24] << 24) | (inv[(s0 >> 16) & 255] << 16) | (inv[(s3 >> 8) & 255] << 8) | inv[s2 & 255]) ^ e1 ^ p1
            out[at + 2] = ((inv[s2 >> 24] << 24) | (inv[(s1 >> 16) & 255] << 16) | (inv[(s0 >> 8) & 255] << 8) | inv[s3 & 255]) ^ e2 ^ p2
            out[at + 3] = ((inv[s3 >> 24] << 24) | (inv[(s2 >> 16) & 255] << 16) | (inv[(s1 >> 8) & 255] << 8) | inv[s0 & 255]) ^ e3 ^ p3
            p0, p1, p2, p3 = c0, c1, c2, c3
        done.append(struct.pack(f">{n}I", *out))
    return b"".join(done)


def _aes256_cbc_system(key: bytes, iv: bytes, data: bytes) -> bytes | None:
    """The same with macOS's CommonCrypto. None when it is not there or does not take the call."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes

        crypt = ctypes.CDLL("/usr/lib/libSystem.B.dylib").CCCrypt
        crypt.restype = ctypes.c_int32
        crypt.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t,
                          ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                          ctypes.POINTER(ctypes.c_size_t)]
        out = ctypes.create_string_buffer(len(data))
        moved = ctypes.c_size_t(0)
        # kCCDecrypt = 1, kCCAlgorithmAES = 0, no options: CBC, the padding left in place
        status = crypt(1, 0, 0, key, len(key), iv, data, len(data), out, len(data), ctypes.byref(moved))
        return out.raw if status == 0 and moved.value == len(data) else None
    except Exception:  # noqa: BLE001 - whatever is wrong with the library, the plain Python still works
        return None


def aes256_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes | None:
    """AES-256-CBC, the padding left in place. None when the sizes are not those of AES."""
    if len(key) != 32 or len(iv) != 16 or not data or len(data) % 16:
        return None
    done = _aes256_cbc_system(key, iv, data)
    return done if done is not None else _aes256_cbc_plain_python(key, iv, data)


def signal_decrypt(blob: bytes, key_b64) -> bytes | None:
    """An attachment as recent Signal Desktop versions keep it on disk: 16 bytes of IV, the
    content in AES-256-CBC, and an HMAC-SHA256 of both. The 64-byte key (first half for the
    cipher, second half for the HMAC) is in Signal's own database. -> the content with Signal's
    own filling at the end (the caller cuts it), or None when the key or the check does not fit."""
    try:
        keys = base64.b64decode(key_b64)
    except (ValueError, TypeError):
        return None
    if len(keys) != 64 or len(blob) < 64 or (len(blob) - 48) % 16:
        return None
    iv, body, mac = blob[:16], blob[16:-32], blob[-32:]
    if not hmac.compare_digest(hmac.new(keys[32:], iv + body, hashlib.sha256).digest(), mac):
        return None
    plain = aes256_cbc_decrypt(keys[:32], iv, body)
    if not plain or not 1 <= plain[-1] <= 16 or plain[-plain[-1]:] != bytes([plain[-1]]) * plain[-1]:
        return None                            # the last block always ends in its own count (PKCS 7)
    return plain[:-plain[-1]]


def signal_attachment_file(root: Path, attachment: dict) -> Path | None:
    """Where one attachment of Signal Desktop is: inside `root` (attachments.noindex) and nowhere
    else, a plain file of about the size Signal wrote down. None when anything is off."""
    rel, size = attachment.get("path"), attachment.get("size")
    if (not isinstance(rel, str) or not rel or "\x00" in rel
            or isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= VOICE_MAX):
        return None
    try:
        base = root.resolve(strict=True)
        source = (root / rel).resolve(strict=True)
        if base not in source.parents or not source.is_file() or source.stat().st_size > size + size // 10 + 4096:
            return None
    except OSError:
        return None
    return source


def signal_attachment(root: Path, attachment: dict) -> bytes | None:
    """One attachment of Signal Desktop as it was sent: decrypted when Signal keeps it encrypted,
    cut to its real size (Signal fills what it encrypts), and checked against the hash Signal
    wrote down. None when anything is off."""
    source = signal_attachment_file(root, attachment)
    if source is None:
        return None
    try:
        blob = source.read_bytes()
    except OSError:
        return None
    size = attachment["size"]
    key = attachment.get("localKey")
    plain = signal_decrypt(blob, key) if key else blob
    if plain is None or len(plain) < size:
        return None
    plain = plain[:size]
    want = attachment.get("plaintextHash")
    if isinstance(want, str) and len(want) == 64 and hashlib.sha256(plain).hexdigest() != want.lower():
        return None
    return plain


def _signal_sent_path() -> Path:
    return CONF_DIR / "voice-sent.json"


def _signal_sent() -> dict:
    """Signal's audio files earlier deliveries took: {the file's place in Signal's folder: the name
    it went under}. Both are random names, no content."""
    try:
        data = json.loads(_signal_sent_path().read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


class SignalAudio:
    """Puts the audio of Signal's voice messages next to the small file, each under a name made
    of its own content. A file an earlier delivery took is only named again, not read. A check
    (`counting`) opens none: it counts the files that would go, by the size Signal wrote down."""

    def __init__(self, folder: Path, target: Path, sent: dict, counting: bool = False):
        self.root = folder / "attachments.noindex"
        self.target = target
        self.sent = sent
        self.counting = counting
        self.new: dict[str, str] = {}
        self.waiting: dict[str, int] = {}

    def __call__(self, attachment) -> str | None:
        rel = attachment.get("path") if isinstance(attachment, dict) else None
        if not isinstance(rel, str) or not rel:
            return None
        if rel in self.sent or rel in self.new:
            return self.sent.get(rel) or self.new[rel]
        if self.counting:
            if signal_attachment_file(self.root, attachment) is not None:
                self.waiting[rel] = attachment["size"]
            return None
        plain = signal_attachment(self.root, attachment)
        kind = audio_kind(plain[:16]) if plain else None
        if kind is None:
            return None
        name = hashlib.sha256(plain).hexdigest() + "." + kind
        self.target.mkdir(parents=True, exist_ok=True)
        path = self.target / name
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(plain)
        self.new[rel] = name
        return name


_SIGNAL_STAGED: dict = {}      # the folder a run stages in -> {place in Signal's folder: name}, until it is delivered


def signal_voice_delivered(out: Path) -> None:
    """After a delivery: remember which of Signal's audio files went and delete the copies here."""
    new = _SIGNAL_STAGED.pop(str(out), None) or {}
    if new:
        write_private(_signal_sent_path(), json.dumps({**_signal_sent(), **new}))
    folder = out / "signal" / "attachments"
    if folder.is_dir() and not folder.is_symlink():
        for path in folder.iterdir():
            if path.is_file() and not path.is_symlink():
                path.unlink()
        _prune(folder)


def signal_normalize(tables: dict, target: Path, audio=None) -> dict:
    """Signal Desktop's rows -> the relay's small format (contacts, groups, messages, meta).
    A group keeps only a hash of its master key, as the import names groups; the owner's own
    'Note to Self' is left out. A message's attachments come from its own row in older versions
    and from the attachments table in recent ones: only their number, and for a voice message
    its kind and length, go into the small format. With voice messages turned on, `audio`
    brings a voice message's file and gives the name it is sent under (`voice_path`)."""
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
    if audio is not None:      # only with voice messages turned on does a file's name go along
        out.execute("ALTER TABLE messages ADD COLUMN voice_path TEXT")
    counts = {"contacts": 0, "groups": 0, "messages": 0, "with_files": 0, "voice": 0}
    in_table = {}
    for a in tables.get("attachments") or []:
        if isinstance(a, dict) and a.get("messageId"):
            in_table.setdefault(a["messageId"], []).append(a)
    voice_files = {}
    for a in tables.get("voice_files") or []:
        if isinstance(a, dict) and a.get("messageId"):
            voice_files.setdefault(a["messageId"], a)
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
        voice_path = None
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
                if audio is not None:
                    voice_path = audio(voice if voice.get("path") else voice_files.get(row.get("id")))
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
        rows.append((row.get("id"), conv, int(sent_at), int(from_me), author, kind, text, n_att, n_reactions, seconds,
                     voice_path))
    if audio is not None:
        out.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        counts["voice_files"] = sum(1 for r in rows if r[10])
    else:
        out.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [r[:10] for r in rows])
    counts["messages"] = len(rows)
    counts["with_files"] = sum(1 for r in rows if r[7])
    counts["voice"] = sum(1 for r in rows if r[5] == "voice")
    out.executemany("INSERT INTO meta VALUES (?, ?)", [("format", SIGNAL_FORMAT), ("exported_at", str(int(time.time())))])
    out.commit()
    out.close()
    os.replace(tmp, target)
    return counts


def signal(out: Path, folder: Path = SIGNAL, config: dict | None = None, checking: bool = False) -> dict:
    if not (folder / "sql" / "db.sqlite").is_file():
        raise Problem(say("no_signal", config, path=folder))
    key = signal_key(folder, config)
    audio = None
    if (config or {}).get("voice"):
        audio = SignalAudio(folder, out / "signal" / "attachments", _signal_sent(), counting=checking)
    with tempfile.TemporaryDirectory(prefix="contacts-relay-") as work:  # 0700, removed at the end
        tables = signal_read(folder, key, Path(work), config)
        counts = signal_normalize(tables, out / "signal" / "signal-desktop.sqlite", audio=audio)
    if audio is not None and checking:
        counts["voice_new"] = len(audio.waiting)
        counts["voice_mb"] = round(sum(audio.waiting.values()) / 1e6)
    elif audio is not None:
        _SIGNAL_STAGED[str(out)] = dict(audio.new)
        counts["voice_new"] = len(audio.new)
        counts["voice_mb"] = round(sum((audio.target / name).stat().st_size for name in set(audio.new.values())) / 1e6)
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
        except ValueError as exc:
            raise Problem(say("gmail_api", config, reason=type(exc).__name__)) from None
        except (OSError, http.client.HTTPException) as exc:  # no connection, or one cut while answering
            if attempt < GMAIL_RETRIES:
                delay = GMAIL_BACKOFF * (2 ** attempt)
                if delay > 0:
                    time.sleep(delay)
                continue
            raise Problem(say("gmail_api", config, reason=type(getattr(exc, "reason", exc)).__name__)) from None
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
    done = subprocess.run(base + ["--exclude", "pronto.json", "--exclude", WA_SENT, f"{out}/", f"{host}:"],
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
            created_files: list | None = None, checking: bool = False) -> dict:
    """Read every source turned on; one that fails does not stop the others."""
    manifest = {"version": VERSION, "sent_at": int(time.time()), "sources": {}, "errors": {}}
    readers = {
        "whatsapp": whatsapp,
        "signal": (lambda dst, config=None: signal(dst, config=config, checking=True)) if checking else signal,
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


def voice_delivered(out: Path) -> None:
    """After a delivery, for both apps: write down which audio files went and delete the copies
    made for sending. They go once; nothing readable stays in the cache."""
    whatsapp_voice_delivered(out / "whatsapp")
    signal_voice_delivered(out)


def app_copies_voice() -> bool:
    """Was the installed copy app built to bring the voice messages' audio?"""
    try:
        with (APP / "Contents" / "Info.plist").open("rb") as f:
            return bool(plistlib.load(f).get("SaudadeVoice"))
    except (OSError, ValueError):
        return False


def voice_report(manifest: dict, config: dict, checking: bool = False) -> list:
    """The lines about voice messages' audio, numbers only. A check says what is on this computer
    whether sending is on or off (the count and the size come before anything is sent)."""
    on = bool((config or {}).get("voice"))
    lines = []
    wa = manifest["sources"].get("whatsapp")
    if wa:
        if on and wa.get("voice_files"):
            lines.append(say("wa_voice", config, files=wa["voice_files"], mb=wa.get("voice_mb", 0)))
        if checking and wa.get("voice_here"):
            lines.append(say("wa_voice_here_on" if on else "wa_voice_here_off", config, files=wa["voice_here"],
                             mb=wa.get("voice_here_mb", 0), script=SCRIPT))
        if on and APP.exists() and not app_copies_voice():
            lines.append(say("wa_voice_app", config))
    sig = manifest["sources"].get("signal")
    if on and sig and sig.get("voice_files") is not None:
        lines.append(say("signal_voice_check" if checking else "signal_voice", config, files=sig["voice_files"],
                         new=sig.get("voice_new", 0), mb=sig.get("voice_mb", 0)))
    return lines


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
        for line in voice_report(manifest, config):
            print(line)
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
        voice_delivered(OUT)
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
    if load_config().get("voice"):        # installing again keeps the choice about voice messages
        config["voice"] = True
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


def app_mark(source: Path, voice: bool) -> str:
    """What says which copy app this is: its source, and whether it was built to bring the
    voice messages' audio."""
    return hashlib.sha256(source.read_bytes() + (b"\0voice" if voice else b"")).hexdigest()


def build_app(target: Path, source: Path = APP_SOURCE, voice: bool = False) -> None:
    """Compile and sign the copy app into `target` (a .app folder). Whether it copies the voice
    messages' audio is decided here, in the program itself: nothing else can turn it on later."""
    code = target / "Contents" / "MacOS" / "saudade-sync"
    code.parent.mkdir(parents=True)
    with (target / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump({
            "CFBundleIdentifier": APP_ID, "CFBundleName": "Saudade Sync",
            "CFBundleExecutable": code.name, "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1",
            "LSBackgroundOnly": True,
            "SaudadeSource": app_mark(source, voice),
            "SaudadeVoice": bool(voice),
        }, f)
    for command in (["/usr/bin/clang", "-O2", "-Wall", *([APP_VOICE_FLAG] if voice else []),
                     "-o", str(code), str(source), "-lsqlite3"],
                    # Hardened runtime: no injected library, no debugger. Ad hoc: macOS ties the
                    # permission to this exact binary.
                    ["/usr/bin/codesign", "--force", "--sign", "-", "--options", "runtime", "--identifier", APP_ID, str(target)],
                    ["/usr/bin/codesign", "--verify", "--strict", str(target)]):
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=300)


def app_is_current(voice: bool = False) -> bool:
    try:
        with (APP / "Contents" / "Info.plist").open("rb") as f:
            built = plistlib.load(f).get("SaudadeSource")
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(APP)], check=True, capture_output=True, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return built == app_mark(APP_SOURCE, voice)


def whatsapp_app(config: dict) -> int:
    """Install the copy app and open the screen where it gets its permission. An app already up to
    date is left alone: a new build is a new binary to macOS, and would need the permission again."""
    if sys.platform != "darwin":
        print(say("app_only_mac", config))
        return 1
    voice = bool((config or {}).get("voice"))
    if APP_SOURCE.is_file() and not app_is_current(voice):
        with tempfile.TemporaryDirectory(prefix="saudade-app-") as tmp:
            fresh = Path(tmp) / APP.name
            try:
                build_app(fresh, voice=voice)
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
            manifest = collect(config or {"sources": list(SOURCES)}, Path(tmp), checking=True)
    for name, info in manifest["sources"].items():
        print(say(OK_KEYS[name], config, **{k: v for k, v in info.items() if k != "ok"}))
    for line in voice_report(manifest, config, checking=True):
        print(line)
    problems += len(manifest["errors"])
    return 1 if problems else 0


def voice(config: dict, state: str | None) -> int:
    """Turn sending the audio of voice messages on or off, or forget what was already sent."""
    if state == "again":
        (OUT / "whatsapp" / WA_SENT).unlink(missing_ok=True)
        _signal_sent_path().unlink(missing_ok=True)
        print(say("voice_again", config))
        return 0
    if state in ("on", "off"):
        config = {**config, "voice": state == "on"}
        write_private(CONF, json.dumps(config, indent=2))
        print(say("voice_on" if state == "on" else "voice_off", config, script=SCRIPT))
        return 0
    print(say("voice_is_on" if config.get("voice") else "voice_is_off", config, script=SCRIPT))
    return 0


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
    v = sub.add_parser("voice")
    v.add_argument("state", nargs="?", choices=("on", "off", "again"),
                   help="send the audio of voice messages too, stop, or send everything again")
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
    if args.cmd == "voice":
        return voice(config, args.state)
    if args.cmd == "update":
        update(config)
        return run(config)
    if args.cmd == "run":
        return run(config)
    uninstall(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
