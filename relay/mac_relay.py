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
                     format of its own: no keys, no sessions, no attachments.

  python3 mac_relay.py install --host USER@HOST --dest /path/to/sources/relay
  python3 mac_relay.py check       what it can read (counts only)
  python3 mac_relay.py run         read and send now
  python3 mac_relay.py uninstall

Standard library only (Python 3.9, as macOS ships it). Needs `brew install sqlcipher` for Signal.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

VERSION = 1
SIGNAL_FORMAT = "1"
HOME = Path.home()
CONF_DIR = HOME / ".config" / "contacts-relay"
CONF = CONF_DIR / "config.json"
KEY = CONF_DIR / "id_ed25519"
SCRIPT = CONF_DIR / "mac_relay.py"
OUT = HOME / "Library" / "Caches" / "contacts-relay" / "out"
LOG = HOME / "Library" / "Logs" / "contacts-relay.log"
LABEL = "org.saudade.relay"
PLIST = HOME / "Library" / "LaunchAgents" / f"{LABEL}.plist"
WHATSAPP = HOME / "Library" / "Group Containers" / "group.net.whatsapp.WhatsApp.shared"
SIGNAL = HOME / "Library" / "Application Support" / "Signal"
SOURCES = ("whatsapp", "signal")
CALL_ANSWERED = {"Accepted", "Joined", "JoinedAdhoc"}

MESSAGES = {
    "pt": {
        "installed": "Instalado: roda a cada {hours} h (e ao entrar no Mac). Registro em {log}.",
        "first_run": "Agora rode uma vez à mão, para o macOS pedir as permissões:\n  python3 {script} run",
        "fda": "WhatsApp: sem permissão para ler {path}. Dê Acesso Total ao Disco a este Python:\n"
               "  Ajustes do Sistema > Privacidade e Segurança > Acesso Total ao Disco > +, e Cmd+Shift+G:\n  {python}",
        "no_whatsapp": "WhatsApp: o WhatsApp Desktop não está neste Mac ({path}).",
        "no_signal": "Signal: o Signal Desktop não está neste Mac ({path}).",
        "no_sqlcipher": "Signal: falta o sqlcipher. Rode: brew install sqlcipher",
        "keychain": "Signal: não consegui a chave no Chaves ({reason}). Na pergunta do macOS, escolha 'Permitir sempre'.",
        "bad_key": "Signal: a chave não abriu o banco ({reason}).",
        "wa_ok": "WhatsApp: {chats:,} conversas, {messages:,} mensagens, {photos:,} fotos de perfil.",
        "signal_ok": "Signal: {contacts:,} contatos, {groups:,} grupos, {messages:,} mensagens.",
        "sent": "Enviado para {host}: {parts}.",
        "send_failed": "Falhou o envio para {host} ({reason}).",
        "nothing": "Nada para enviar.",
        "busy": "Outra rodada já está em andamento.",
        "key_added": "Chave do sincronizador autorizada em {host} (só grava em {dest}).",
        "uninstalled": "Desinstalado. Em {host}, apague de ~/.ssh/authorized_keys a linha que termina em contacts-relay.",
        "not_installed": "Ainda não instalado: rode install primeiro.",
    },
    "en": {
        "installed": "Installed: runs every {hours} h (and at login). Log in {log}.",
        "first_run": "Now run it once by hand, so macOS asks for the permissions:\n  python3 {script} run",
        "fda": "WhatsApp: no permission to read {path}. Give this Python Full Disk Access:\n"
               "  System Settings > Privacy & Security > Full Disk Access > +, then Cmd+Shift+G:\n  {python}",
        "no_whatsapp": "WhatsApp: WhatsApp Desktop is not on this Mac ({path}).",
        "no_signal": "Signal: Signal Desktop is not on this Mac ({path}).",
        "no_sqlcipher": "Signal: sqlcipher is missing. Run: brew install sqlcipher",
        "keychain": "Signal: could not get the key from the Keychain ({reason}). When macOS asks, choose 'Always Allow'.",
        "bad_key": "Signal: the key did not open the database ({reason}).",
        "wa_ok": "WhatsApp: {chats:,} chats, {messages:,} messages, {photos:,} profile pictures.",
        "signal_ok": "Signal: {contacts:,} contacts, {groups:,} groups, {messages:,} messages.",
        "sent": "Sent to {host}: {parts}.",
        "send_failed": "Sending to {host} failed ({reason}).",
        "nothing": "Nothing to send.",
        "busy": "Another run is in progress.",
        "key_added": "Relay key authorized on {host} (it can only write into {dest}).",
        "uninstalled": "Uninstalled. On {host}, delete the line ending in contacts-relay from ~/.ssh/authorized_keys.",
        "not_installed": "Not installed yet: run install first.",
    },
}


class Problem(Exception):
    """Something the owner can fix; the message says how."""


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


def whatsapp(out: Path, folder: Path = WHATSAPP, config: dict | None = None) -> dict:
    chat = folder / "ChatStorage.sqlite"
    if not folder.exists():
        raise Problem(say("no_whatsapp", config, path=folder))
    try:
        with chat.open("rb"):
            pass
    except PermissionError:
        raise Problem(say("fda", config, path=folder, python=os.path.realpath(sys.executable))) from None
    except FileNotFoundError:
        raise Problem(say("no_whatsapp", config, path=chat)) from None
    copy_sqlite(chat, out / "whatsapp" / "ChatStorage.sqlite")
    if (folder / "ContactsV2.sqlite").is_file():
        copy_sqlite(folder / "ContactsV2.sqlite", out / "whatsapp" / "ContactsV2.sqlite")
    con = sqlite3.connect(out / "whatsapp" / "ChatStorage.sqlite")
    try:
        chats = con.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0]
        messages = con.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0]
    finally:
        con.close()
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
        done = subprocess.run(["/usr/bin/security", "find-generic-password", "-w", "-s", "Signal Safe Storage"],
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


def signal_normalize(tables: dict, target: Path) -> dict:
    """Signal Desktop's rows -> the relay's small format (contacts, groups, messages, meta).
    A group keeps only a hash of its master key, as the import names groups; the owner's own
    'Note to Self' is left out."""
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
                               kind TEXT, text TEXT, n_att INTEGER, n_reactions INTEGER);
    """)
    counts = {"contacts": 0, "groups": 0, "messages": 0}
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
        n_att = n_reactions = 0
        if mtype in ("incoming", "outgoing"):
            from_me = mtype == "outgoing"
            body = row.get("body") if row.get("body") is not None else j.get("body")
            attachments = j.get("attachments") or []
            n_att = len(attachments) if isinstance(attachments, list) else 0
            reactions = j.get("reactions") or []
            n_reactions = len(reactions) if isinstance(reactions, list) else 0
            if j.get("deletedForEveryone") or row.get("isErased") or j.get("isErased"):
                kind, body = "deleted", None
            elif j.get("sticker"):
                kind = "sticker"
            elif body:
                kind = "text"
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
        rows.append((row.get("id"), conv, int(sent_at), int(from_me), author, kind, text, n_att, n_reactions))
    out.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    counts["messages"] = len(rows)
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


def collect(config: dict, out: Path = OUT) -> dict:
    """Read every source turned on; one that fails does not stop the others."""
    manifest = {"version": VERSION, "sent_at": int(time.time()), "sources": {}, "errors": {}}
    readers = {"whatsapp": whatsapp, "signal": signal}
    for name in config.get("sources") or SOURCES:
        try:
            manifest["sources"][name] = readers[name](out, config=config)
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
    try:
        manifest = collect(config)
        for name, info in manifest["sources"].items():
            print(say("wa_ok" if name == "whatsapp" else "signal_ok", config,
                      **{k: v for k, v in info.items() if k != "ok"}))
        parts = sorted(manifest["sources"])
        if not parts:
            print(say("nothing", config))
            log("nada para enviar; erros: " + ", ".join(sorted(manifest["errors"])))
            return 1
        send(config, OUT, manifest)
        print(say("sent", config, host=config["host"], parts=", ".join(parts)))
        log("enviado: " + ", ".join(f"{n} {manifest['sources'][n].get('messages', 0)} msgs" for n in parts)
            + ("; erros: " + ", ".join(sorted(manifest["errors"])) if manifest["errors"] else ""))
        return 0
    except Problem as exc:
        print(exc)
        log(str(exc)[:200])
        return 1
    finally:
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


def uninstall(config: dict) -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    print(say("uninstalled", config, host=config.get("host", "?")))


def check(config: dict) -> int:
    """What can be read here, counts only, without sending anything."""
    problems = 0
    with tempfile.TemporaryDirectory(prefix="contacts-relay-check-") as tmp:
        manifest = collect(config or {"sources": list(SOURCES)}, Path(tmp))
    for name, info in manifest["sources"].items():
        print(say("wa_ok" if name == "whatsapp" else "signal_ok", config, **{k: v for k, v in info.items() if k != "ok"}))
    problems += len(manifest["errors"])
    return 1 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mac_relay.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install")
    i.add_argument("--host", required=True, help="user@host of the machine running Saudade")
    i.add_argument("--dest", required=True, help="absolute path of its sources/relay folder")
    i.add_argument("--rrsync", default="/usr/bin/rrsync", help="rrsync's path on that machine")
    i.add_argument("--every-hours", type=float, default=4)
    i.add_argument("--sources", default=",".join(SOURCES), help="whatsapp,signal")
    i.add_argument("--lang", choices=("pt", "en"), default=None)
    sub.add_parser("run")
    sub.add_parser("check")
    sub.add_parser("uninstall")
    args = ap.parse_args(argv)
    if args.cmd == "install":
        sources = [s for s in args.sources.split(",") if s in SOURCES]
        install(args.host, args.dest, args.rrsync, args.every_hours, sources, args.lang)
        return 0
    config = load_config()
    if args.cmd == "check":
        return check(config)
    if not config.get("host"):
        print(say("not_installed", config))
        return 1
    if args.cmd == "run":
        return run(config)
    uninstall(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
