"""What the relay on the owner's other computer sends (relay/mac_relay.py).

The computer where the apps run (WhatsApp Desktop, Signal Desktop, Gmail OAuth) reads their data
and sends them here over ssh, with a key that can only write into `sources/relay/` (rrsync,
write only). This machine never holds a password, session, token or key of those accounts. The relay
sends its files first and `pronto.json` (counts only) last; a systemd path unit watches that file
and runs `contacts relay receive`, which imports the sources and runs the fast chain.

  contacts relay install   the folder, the systemd units, and what to run on the Mac
  contacts relay receive   import what arrived and update (what the unit runs)
  contacts relay status    when each part last arrived (numbers only)
"""

from __future__ import annotations

import getpass
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import paths
from .i18n import t

try:
    import fcntl
except ImportError:  # Windows has no fcntl: `_lock` uses msvcrt there
    fcntl = None

UNIT = "contacts-relay"
MANIFEST = "pronto.json"
PARTS = {
    "whatsapp": ("ChatStorage.sqlite", "ContactsV2.sqlite"),
    "signal": ("signal-desktop.sqlite",),
    "gmail": ("**/*.mbox",),
}


def inbox() -> Path:
    return paths.SOURCES / "relay"


def _units(repo: Path, uv: str, folder: Path) -> dict[str, str]:
    return {
        f"{UNIT}.path": (
            "[Unit]\n"
            "Description=Contacts: o que o sincronizador mandou\n\n"
            "[Path]\n"
            f"PathChanged={folder / MANIFEST}\n\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        ),
        f"{UNIT}.service": (
            "[Unit]\n"
            "Description=Contacts: importar o que o sincronizador mandou\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"WorkingDirectory={repo}\n"
            f"ExecStart={uv} run --no-sync contacts sincronizador receber\n"
            "Nice=10\n"
        ),
    }


def install(enable: bool = True) -> None:
    folder = inbox()
    folder.mkdir(parents=True, exist_ok=True)
    repo = paths.ROOT
    uv = shutil.which("uv") or "uv"
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    for name, text in _units(repo, uv, folder).items():
        (unit_dir / name).write_text(text)
    if enable:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "--user", "enable", "--now", f"{UNIT}.path"], check=False)
    rrsync = shutil.which("rrsync") or "/usr/bin/rrsync"
    host = f"{getpass.getuser()}@{socket.gethostname()}"
    print(t("Pronto deste lado: a pasta {folder} recebe, e a unidade {unit}.path importa o que chegar.",
            folder=folder, unit=UNIT))
    print()
    print(t("No outro computador (o Mac), num terminal:"))
    print(f"  scp {host}:{repo / 'relay' / 'mac_relay.py'} ~/mac_relay.py")
    print(f"  python3 ~/mac_relay.py install --host {host} --dest {folder} --rrsync {rrsync}")
    print(t("Troque {host} pelo nome com que o Mac chega a esta máquina por ssh, se for outro.", host=host))


def _lock():
    path = paths.DATA / "relay.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:  # held by another run (BlockingIOError on Unix)
        handle.close()
        return None
    return handle


def read_manifest(folder: Path | None = None) -> dict | None:
    path = (folder or inbox()) / MANIFEST
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _part_here(folder: Path, name: str, files: tuple[str, ...]) -> bool:
    base = folder / name
    if not base.is_dir():
        return False
    if "*" in files[0]:
        return any(p.is_file() and not p.name.startswith(".") for p in base.glob(files[0]))
    return (base / files[0]).is_file()


def arrived(manifest: dict | None) -> list[str]:
    """The parts the relay says it sent and that are here."""
    if not manifest:
        return []
    sent = manifest.get("sources") or {}
    folder = inbox()
    return [name for name, files in PARTS.items()
            if (sent.get(name) or {}).get("ok") and _part_here(folder, name, files)]


def _log(line: str) -> None:
    path = paths.DATA / "relay.log"
    with path.open("a") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M ") + line + "\n")


def _ingest_gmail() -> dict:
    from . import db, identity, ingest

    con = db.connect()
    try:
        prev_at = db.get_meta(con, "ingested_at")
        info = ingest.ingest_incremental(con, folder=inbox() / "gmail")
        if info["messages"] or info["touched_messages"]:
            from . import text_index

            identity.identify_incremental(
                con,
                touched_messages=info["touched_messages"],
                prev_ingested_at=prev_at,
            )
            text_index.sync(con, chat=False, email=True)
        if info["files"]:
            print(t(
                "Gmail do sincronizador: {files} arquivo(s), {messages} mensagem(ns) nova(s), {merged} já existente(s).",
                files=info["files"],
                messages=info["messages"],
                merged=info["merged"],
            ))
        return info
    finally:
        con.close()


def receive(run_chain=None) -> int:
    """Import what arrived and run the fast chain. Returns the number of parts imported."""
    from . import db

    handle = _lock()
    if handle is None:
        print(t("O sincronizador já está importando; esta chegada entra na próxima."))
        return 0
    try:
        manifest = read_manifest()
        parts = arrived(manifest)
        errors = sorted((manifest or {}).get("errors") or {})
        _log("chegou: " + (", ".join(parts) or "nada") + (f"; com erro no Mac: {', '.join(errors)}" if errors else ""))
        if not parts:
            print(t("Nada novo do sincronizador."))
            return 0
        print(t("Do sincronizador: {parts}.", parts=", ".join(parts)))
        gmail_info = None
        if run_chain is None:
            from . import backup, pipeline

            if Path(db.DB).exists():
                backup.backup(keep_today=True)
            if "gmail" in parts:
                gmail_info = _ingest_gmail()
            pipeline.run_all(gpu=False, backup=False)
        else:
            if "gmail" in parts:
                gmail_info = _ingest_gmail()
            run_chain()
        con = db.connect()
        last_record = {
            "at": int(time.time()),
            "parts": parts,
            "sent_at": (manifest or {}).get("sent_at"),
        }
        if gmail_info is not None:
            last_record["gmail"] = {
                "files": gmail_info["files"],
                "messages": gmail_info["messages"],
                "merged": gmail_info["merged"],
            }
        db.set_meta(con, "relay:last", json.dumps(last_record))
        con.commit()
        con.close()
        _log("importado: " + ", ".join(parts))
        return len(parts)
    finally:
        handle.close()


def _fast_chain() -> None:
    """Sources, people, matches, e-mails and circles, as the screen's 'Atualizar' does: the
    owner's decisions are copied every time, the whole database once a day."""
    from . import backup, db, pipeline

    if Path(db.DB).exists():
        backup.backup(keep_today=True)
    pipeline.run_all(gpu=False, backup=False)


def status() -> None:
    from . import db

    folder = inbox()
    manifest = read_manifest()
    if manifest is None:
        print(t("Nada chegou do sincronizador ainda ({folder}).", folder=folder))
        return
    sent_at = manifest.get("sent_at")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(sent_at)) if isinstance(sent_at, (int, float)) else "?"
    print(t("Última remessa: {when}.", when=when))
    for name, info in sorted((manifest.get("sources") or {}).items()):
        counts = {k: v for k, v in (info or {}).items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        mark = t("ok") if (info or {}).get("ok") else t("faltou")
        print(f"  {name}: {mark}" + "".join(f", {k} {v:,}" for k, v in sorted(counts.items())))
    for name, err in sorted((manifest.get("errors") or {}).items()):
        print(f"  {name}: {t('erro no Mac')} ({err})")
    con = db.connect()
    row = con.execute("SELECT value FROM meta WHERE key = 'relay:last'").fetchone() if "meta" in {
        r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} else None
    con.close()
    if row:
        last = json.loads(row[0])
        print(t("Importado aqui: {when}.", when=time.strftime("%Y-%m-%d %H:%M", time.localtime(last["at"]))))


def register(sub) -> list[str]:
    p = sub.add_parser("sincronizador", help=t("recebe o que o sincronizador do outro computador manda "
                                               "(WhatsApp Desktop, Signal Desktop, Gmail)"))
    rsub = p.add_subparsers(dest="relay_cmd", required=True)
    i = rsub.add_parser("instalar", help=t("prepara a pasta e o serviço que importa o que chegar, e mostra o "
                                           "que rodar no outro computador"))
    i.add_argument("--sem-ativar", dest="sem_ativar", action="store_true",
                   help=t("só escreve as unidades do systemd, sem ligar"))
    rsub.add_parser("receber", help=t("importa o que chegou e atualiza pessoas e círculos (o serviço roda sozinho)"))
    rsub.add_parser("estado", help=t("quando chegou a última remessa e o que veio (só números)"))
    return ["sincronizador"]


def run(args) -> None:
    if args.relay_cmd == "instalar":
        install(enable=not args.sem_ativar)
    elif args.relay_cmd == "receber":
        receive()
    elif args.relay_cmd == "estado":
        status()
    else:  # pragma: no cover - argparse refuses anything else
        sys.exit(2)
