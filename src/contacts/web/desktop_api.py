"""What the pages ask of the desktop app (`contacts.desktop`): open a link in the user's own
browser or mail program, save a file where downloads go, bring the window forward, leave.

These routes exist only while the app runs (`SHELL` set). The terminal's `contacts web` leaves
it unset: a page opened from another computer through a tunnel must never make this machine
open a program or write a file outside the database.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from ..i18n import t
from . import actions
from .server import route

SHELL = None   # contacts.desktop.Shell while the app runs

# Links the pages show: sites and profiles, and the programs a person is reached through.
SCHEMES = frozenset({"http", "https", "mailto", "tel", "sms", "whatsapp", "sgnl", "tg"})
MAX_URL = 8000
MAX_NAME = 120
_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
# Names Windows keeps for devices: a file cannot be called that, with or without extension.
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)


# What the page must send to erase everything: a fixed code, so no stray request does it.
ERASE_CODE = "erase-everything"


def own_folder() -> bool:
    """The data lives in the app's own folder (not in a developer's checkout, and not in
    demonstration mode): only then may a page show where it is and offer to erase it."""
    from .. import demo_mode, desktop

    return SHELL is not None and desktop.OWN_HOME and not demo_mode.active()


def state() -> dict | None:
    """For /api/meta: how the pages are being shown, or None outside the app."""
    return {"mode": SHELL.mode, "own_data": own_folder()} if SHELL is not None else None


def _shell():
    if SHELL is None:
        raise actions.NotFound()
    SHELL.touch()
    return SHELL


def _launch(target: str) -> None:
    """Hand a link or a file to the system, as one argument (never through a shell)."""
    if sys.platform == "win32":
        os.startfile(target)  # noqa: S606  (the scheme was checked; no command line is built)
    elif sys.platform == "darwin":
        subprocess.run(["open", target], check=False, timeout=30)
    else:
        subprocess.run(["xdg-open", target], check=False, timeout=30)


def downloads_dir() -> Path:
    folder = Path.home() / "Downloads"
    return folder if folder.is_dir() else Path.home()


def safe_name(name: str) -> str:
    """A file name that is only a name: no folders, no control characters, nothing a system
    reserves."""
    name = _UNSAFE.sub("_", str(name or "")).strip(" .")[:MAX_NAME] or "saudade.txt"
    return f"_{name}" if _RESERVED.match(name) else name


def free_path(folder: Path, name: str) -> Path:
    """`name` in `folder`, numbered when one is already there: nothing is ever overwritten."""
    stem, suffix = Path(name).stem, Path(name).suffix
    path, n = folder / name, 1
    while path.exists():
        n += 1
        path = folder / f"{stem} ({n}){suffix}"
    return path


@route("GET", "/api/desktop/ping")
def get_ping(con, query, body):
    shell = _shell()
    return {"app": "saudade", "mode": shell.mode}


@route("POST", "/api/desktop/show")
def post_show(con, query, body):
    shell = _shell()
    shell.show()
    return {"app": "saudade", "ok": True}


@route("POST", "/api/desktop/quit")
def post_quit(con, query, body):
    shell = _shell()
    shell.quit()
    return {"app": "saudade", "ok": True}


@route("POST", "/api/desktop/open")
def post_open(con, query, body):
    """Open a link outside the app's window: the browser for a site, the mail program for an
    address, the messenger for its own links."""
    from .. import demo_mode

    _shell()
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.campaign_send_error(), code="demo_mode")
    url = body.get("url")
    if not isinstance(url, str) or not url or len(url) > MAX_URL or re.search(r"[\x00-\x20\x7f]", url):
        raise actions.BadRequest(t("endereço inválido"), code="invalid_param")
    parts = urlsplit(url)
    if parts.scheme.lower() not in SCHEMES:
        raise actions.BadRequest(t("este tipo de endereço não abre fora do Saudade"), code="scheme")
    if parts.scheme.lower() in ("http", "https") and not parts.netloc:
        raise actions.BadRequest(t("endereço inválido"), code="invalid_param")
    try:
        _launch(url)
    except (OSError, subprocess.SubprocessError):
        raise actions.BadRequest(t("não consegui abrir este endereço neste computador"), code="open_failed") from None
    return {"ok": True}


@route("POST", "/api/desktop/save")
def post_save(con, query, body):
    """Write a text file the page built (a list as CSV) into the user's Downloads folder."""
    _shell()
    text = body.get("text")
    if not isinstance(text, str):
        raise actions.BadRequest(t("nada para salvar"), code="invalid_param")
    folder = downloads_dir()
    path = free_path(folder, safe_name(body.get("name")))
    try:
        path.write_text(text, encoding="utf-8", newline="")
    except OSError:
        raise actions.BadRequest(t("não consegui salvar o arquivo na pasta de downloads"), code="save_failed") from None
    return {"ok": True, "name": path.name, "folder": folder.name}


@route("POST", "/api/desktop/reveal")
def post_reveal(con, query, body):
    """Show the app's own folder (the database, the exports received, the log) in the file
    manager. No path comes from the page."""
    _shell()
    from .. import paths

    try:
        _launch(str(paths.ROOT))
    except (OSError, subprocess.SubprocessError):
        raise actions.BadRequest(t("não consegui abrir a pasta"), code="open_failed") from None
    return {"ok": True}


def _size(folder: Path) -> int:
    """Bytes under `folder`, without following links out of it."""
    total, stack = 0, [folder]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                else:
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


@route("GET", "/api/desktop/data")
def get_data(con, query, body):
    """Where everything is kept on this computer, and how much room it takes."""
    _shell()
    if not own_folder():
        raise actions.NotFound()
    from .. import desktop, paths

    root = Path(paths.ROOT)
    return {"folder": str(root), "bytes": sum(_size(path) for _part, path in desktop.own_paths(root))}


@route("POST", "/api/desktop/start-over")
def post_start_over(con, query, body):
    """Erase everything and start over: the app closes, erases its folder and opens again as
    on its first day. Nothing is erased while the app is open."""
    shell = _shell()
    if not own_folder():
        raise actions.NotFound()
    if body.get("confirm") != ERASE_CODE:
        raise actions.BadRequest(t("confirmação ausente"), code="not_confirmed")
    from .. import desktop, paths
    from .server import JOBS, VOICE_JOBS

    busy = JOBS.running() or VOICE_JOBS.running()
    if busy:
        raise actions.BadRequest(
            t("Há um trabalho rodando ({label}). Espere terminar antes de apagar tudo.", label=busy["label"]),
            code="busy")
    try:
        desktop.ask_start_over(Path(paths.ROOT))
    except (OSError, RuntimeError):
        raise actions.BadRequest(t("não consegui preparar a limpeza da pasta"), code="start_over_failed") from None
    threading.Timer(1.5, shell.quit).start()   # after the page has read the answer
    return {"ok": True}
