"""The desktop app: Saudade in a window of its own, for people who never open a terminal.

The app is the same local web server and the same pages, shown in a native window (the
system's own web view) instead of a browser tab. It keeps everything in one folder of the
user's account (`home_dir`), listens on 127.0.0.1 only, and opens one instance per folder:
starting it again brings the open window forward.

    saudade                 the app
    saudade --browser       no window: open the pages in the default browser
    saudade --cli ARGS…     the `contacts` command line on the app's folder
    saudade --smoke         self-test in a throwaway folder (what the installers' build runs)

Nothing here may import `contacts.paths` (or anything that does) at module level: the
folder is chosen first (`prepare`), and every other module reads it when imported.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import multiprocessing
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

APP = "Saudade"
HOME_ENV = "SAUDADE_HOME"
# The app's own ports, tried in order (the terminal's `contacts web` keeps 8765). A steady
# port keeps what the pages store in the web view (the language chosen, the last visit).
PORTS = tuple(range(47650, 47660))
STATE_FILE = "app.json"
# "Erase everything and start over" (Preferences): the page leaves this note in the app's
# folder, and the app erases its own parts of the folder as it closes (or as it next opens).
START_OVER = "start-over.json"
SWITCH_MODE = "switch-mode.json"   # switch between the user's own base and `<home>/demo`
OWN_PARTS = ("data", "sources", "webview", "logs", "demo")   # all the app keeps; nothing else is touched
BUNDLE_ID = "org.saudade.app"   # the Mac app's name for the system (as in packaging/saudade.spec)
# The folder is the app's own (the system's place, $SAUDADE_HOME or --home). False on a
# developer's checkout, whose `data/` and `sources/` the app must never offer to erase.
OWN_HOME = False
REAL_HOME: Path | None = None
DEMO_ACTIVE = False
SERVED = False   # this process opened the app itself (it did not hand over to one already open)
_LOG = None      # the log file of an installed app, while it is open
IDLE_QUIT = 300        # browser mode: seconds without a sign of the page before the app leaves
WINDOW = (1280, 860)
MIN_WINDOW = (400, 560)
SCREEN_MARGIN = (40, 110)   # what the system's bars and the window's own frame take
START_ENV = "SAUDADE_START_AT"   # a screen to open at, for a check that takes its picture: "#/welcome?step=2"
LOG_BYTES = 2_000_000


# ------------------------------------------------------------------ the user's folder

def home_dir(platform: str | None = None, env=None, user_home: Path | str | None = None) -> Path:
    """Where the app keeps the database, the exports received and its settings: the place
    each system reserves for an application's own data, or $SAUDADE_HOME."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if env.get(HOME_ENV):
        return Path(env[HOME_ENV]).expanduser()
    base = Path(user_home) if user_home else Path.home()
    if platform == "darwin":
        return base / "Library" / "Application Support" / APP
    if platform.startswith("win"):
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else base / "AppData" / "Local") / APP
    data = env.get("XDG_DATA_HOME")
    return (Path(data) if data else base / ".local" / "share") / APP.lower()


def prepare(home: Path | str | None = None, *, demo: bool = False) -> Path:
    """Point the whole program at the app's folder (or `<home>/demo` when `demo=True`),
    before any module reads `paths`. A CONTACTS_ROOT already set (a developer's own checkout)
    is kept."""
    global OWN_HOME, REAL_HOME, DEMO_ACTIVE
    own = True
    if home is None and os.environ.get("CONTACTS_REAL_ROOT"):
        home = os.environ["CONTACTS_REAL_ROOT"]
        own = not bool(os.environ.get("CONTACTS_FROM_CHECKOUT"))
    elif home is None and os.environ.get("CONTACTS_ROOT"):
        home, own = os.environ["CONTACTS_ROOT"], False
    real_home = (Path(home) if home is not None else home_dir()).expanduser().resolve()
    # A folder that holds the program's source is somebody's working copy, however it was
    # given: its `data/` and `sources/` are never the app's to erase.
    if (real_home / ".git").exists() or (real_home / "pyproject.toml").is_file():
        own = False
    active_home = (real_home / "demo") if demo else real_home
    loaded = sys.modules.get("contacts.paths")
    if loaded is not None and Path(loaded.ROOT).resolve() != active_home:
        raise RuntimeError("contacts.paths was imported before the app's folder was chosen")
    os.environ["CONTACTS_ROOT"] = str(active_home)
    if demo:
        os.environ["CONTACTS_REAL_ROOT"] = str(real_home)
        os.environ["CONTACTS_DEMO"] = "1"
    else:
        os.environ.pop("CONTACTS_REAL_ROOT", None)
        os.environ.pop("CONTACTS_DEMO", None)
    OWN_HOME = False if demo else own
    REAL_HOME = real_home
    DEMO_ACTIVE = bool(demo)
    (active_home / "data").mkdir(parents=True, exist_ok=True)
    (active_home / "sources").mkdir(parents=True, exist_ok=True)
    return active_home


# ------------------------------------------------------------------ erase everything, start over

def ask_start_over(home: Path) -> None:
    """Leave the note that makes the app erase its folder as it closes. Only the app's own
    folder can be asked this: never a developer's checkout."""
    if not OWN_HOME:
        raise RuntimeError("this folder is not the app's own")
    (Path(home) / START_OVER).write_text(json.dumps({"asked": int(time.time())}), encoding="utf-8")


def start_over_asked(home: Path) -> bool:
    return OWN_HOME and (Path(home) / START_OVER).is_file()


def _remove(path: Path) -> None:
    """Remove one of the app's parts. A link is removed as a link: what it points to, outside
    the app's folder, is not ours to erase."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path, onexc=_unlock_and_retry)


def _unlock_and_retry(remove, path, _error) -> None:
    """A file marked read-only (an export copied from a disc, on Windows) is still the app's
    to erase: make it writable and try once more."""
    os.chmod(path, 0o700)
    remove(path)


def own_paths(home: Path) -> list[tuple[str, Path]]:
    """All the app keeps: its parts of the folder and, for the installed Mac app, what the
    system's web view stores under the app's name outside the folder (its cache holds the
    photos of people the pages showed). On Windows the web view's storage is `webview/`."""
    paths = [(part, Path(home) / part) for part in OWN_PARTS]
    if frozen() and sys.platform == "darwin":
        library = Path.home() / "Library"
        paths += [(f"{kind}/{BUNDLE_ID}", library / kind / BUNDLE_ID) for kind in ("WebKit", "Caches", "HTTPStorages")]
    return paths


def erase(home: Path, patience: float = 0.0) -> list[str]:
    """Erase what the app keeps (`own_paths`), and then the note that asked for it. Returns
    the parts that could not be removed (a file still held by a program that is closing, on
    Windows): the note stays, and the next start tries again. Anything else the person put in
    the folder is left alone."""
    home = Path(home)
    if not start_over_asked(home):
        return []
    deadline = time.monotonic() + patience
    while True:
        left = []
        for part, path in own_paths(home):
            try:
                _remove(path)
            except OSError:
                pass
            if path.is_symlink() or path.exists():
                left.append(part)
        if not left or time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if not left:
        with contextlib.suppress(OSError):
            (home / START_OVER).unlink()
    return left


def _open_now(home: Path) -> int | None:
    """The port of the app already open on this folder, if there is one."""
    from . import db
    from .web import server

    return running_instance(home, server.stored_key(server.key_file(db.DB)))


def _stop_logging() -> None:
    """Let go of the log file `log_to_file` opened (it lives in the folder about to be erased)."""
    global _LOG
    stream, _LOG = _LOG, None
    if stream is None:
        return
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    with contextlib.suppress(Exception):
        stream.close()


def ask_switch(real_home: Path, target: str) -> None:
    """Leave a note in `real_home` asking the closing app to reopen on `demo` or `real`."""
    if target not in ("demo", "real"):
        raise ValueError(target)
    real_home = Path(real_home)
    real_home.mkdir(parents=True, exist_ok=True)
    (real_home / SWITCH_MODE).write_text(
        json.dumps({"target": target, "asked": int(time.time())}),
        encoding="utf-8",
    )


def consume_switch(real_home: Path) -> str | None:
    """Read and remove `switch-mode.json` from `real_home`, returning 'demo', 'real', or None."""
    note = Path(real_home) / SWITCH_MODE
    if not note.is_file():
        return None
    target = None
    with contextlib.suppress(OSError, ValueError, TypeError):
        data = json.loads(note.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("target") in ("demo", "real"):
            target = data["target"]
    with contextlib.suppress(OSError):
        note.unlink()
    return target


def _open_again(home: Path, *, demo: bool = False, browser: bool = False, allow_unfrozen: bool = False) -> None:
    """Start the app again on `home` (or `<home>/demo` when `demo=True`)."""
    if not frozen() and not allow_unfrozen:
        return
    import subprocess

    env = {k: v for k, v in os.environ.items()
           if k not in ("CONTACTS_ROOT", "CONTACTS_REAL_ROOT", "CONTACTS_DEMO", "CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB")}
    if frozen():
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        cmd = [sys.executable, "--home", str(home)]
    else:
        cmd = [sys.executable, "-m", "contacts.desktop", "--home", str(home)]
    if demo:
        cmd.append("--demo")
    if browser:
        cmd.append("--browser")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    with contextlib.suppress(Exception):
        subprocess.Popen(cmd, env=env, close_fds=True, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=sys.platform != "win32")


def frozen() -> bool:
    """Running from an installed app (a PyInstaller bundle), not from a checkout."""
    return bool(getattr(sys, "frozen", False))


def log_to_file(home: Path) -> Path:
    """An installed app has no terminal: what the program prints (aggregate counts and error
    types, never names or message text) goes to a small log in the app's folder."""
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "saudade.log"
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_BYTES:
            os.replace(path, logs / "saudade.1.log")
    global _LOG
    stream = _LOG = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = stream
    print(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {APP} {version()} {sys.platform}")
    return path


def version() -> str:
    try:
        from importlib.metadata import version as dist_version

        return dist_version("saudade")
    except Exception:  # a bundle without the package's metadata
        return os.environ.get("SAUDADE_VERSION", "0")


# ------------------------------------------------------------------ one instance per folder

def _state_path(home: Path) -> Path:
    return home / "data" / STATE_FILE


def _ask(port: int, key: str, path: str, post: bool = False, timeout: float = 2.0) -> dict | None:
    """One request to an app that may be listening on this machine; None when nobody answers
    as Saudade with this folder's key."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method="POST" if post else "GET",
        data=b"{}" if post else None,
        headers={"X-Contatos-Key": key, "Content-Type": "application/json",
                 "Origin": f"http://127.0.0.1:{port}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            answer = json.load(response)
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return answer if isinstance(answer, dict) and answer.get("app") == "saudade" else None


def running_instance(home: Path, key: str) -> int | None:
    """The port of the app already open on this folder, if there is one."""
    try:
        port = int(json.loads(_state_path(home).read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return port if _ask(port, key, "/api/desktop/ping") else None


def _bind(server_module, ports=PORTS):
    for port in ports:
        try:
            return server_module.make_server(port)
        except OSError:
            continue
    return server_module.make_server(0)


# ------------------------------------------------------------------ the shell the pages talk to

class Shell:
    """What the running app offers the pages through /api/desktop/*: bring the window
    forward, leave, and (browser mode) know the page is still open."""

    def __init__(self, mode: str) -> None:
        self.mode = mode                  # "window" | "browser"
        self.window = None
        self.leaving = threading.Event()
        self.seen = time.monotonic()

    def touch(self) -> None:
        self.seen = time.monotonic()

    def show(self) -> None:
        window = self.window
        if window is None:
            return
        with contextlib.suppress(Exception):
            window.restore()
        with contextlib.suppress(Exception):
            window.show()

    def quit(self) -> None:
        self.leaving.set()
        window = self.window
        if window is not None:
            with contextlib.suppress(Exception):
                window.destroy()


def _texts() -> dict[str, str]:
    """The window's own words (close confirmation, the Mac menu), in the user's language."""
    from .i18n import t

    return {
        "global.quitConfirmation": t("O Saudade ainda está trabalhando. Sair agora interrompe esse trabalho. Sair mesmo assim?"),
        "global.quit": t("Sair"),
        "global.cancel": t("Cancelar"),
        "global.ok": t("OK"),
        "cocoa.menu.about": t("Sobre"),
        "cocoa.menu.services": t("Serviços"),
        "cocoa.menu.view": t("Visualizar"),
        "cocoa.menu.edit": t("Editar"),
        "cocoa.menu.hide": t("Ocultar"),
        "cocoa.menu.hideOthers": t("Ocultar outros"),
        "cocoa.menu.showAll": t("Mostrar todos"),
        "cocoa.menu.quit": t("Sair"),
        "cocoa.menu.fullscreen": t("Tela cheia"),
        "cocoa.menu.cut": t("Recortar"),
        "cocoa.menu.copy": t("Copiar"),
        "cocoa.menu.paste": t("Colar"),
        "cocoa.menu.selectAll": t("Selecionar tudo"),
    }


def _web_view_ready() -> bool:
    """Can a window be opened here? On Windows the pages need the Edge WebView2 runtime (part
    of Windows 11, installed with the app elsewhere): the old engine cannot run them."""
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    if sys.platform == "win32":
        try:
            from webview.platforms import winforms

            return bool(winforms.is_chromium)
        except Exception:
            return False
    if sys.platform.startswith("linux"):
        try:
            import gi  # noqa: F401
        except Exception:
            try:
                import qtpy  # noqa: F401
            except Exception:
                return False
    return True


class Awake:
    """While a job runs the computer does not fall asleep on its own, and the system does not
    slow the app down for being behind other windows: reading a large mailbox takes an hour.
    Asked of the system only for as long as the job lasts. Linux: nothing is asked."""

    def __init__(self) -> None:
        self.held = False
        self._token = None

    def set(self, wanted: bool) -> bool:
        """Returns whether the system is holding the computer awake for us now."""
        if wanted == self.held:
            return self.held
        try:
            if sys.platform == "darwin":
                from Foundation import NSProcessInfo

                info = NSProcessInfo.processInfo()
                if wanted:   # NSActivityUserInitiated: no idle sleep, no App Nap
                    self._token = info.beginActivityWithOptions_reason_(0x00FFFFFF, "a job is running")
                    self.held = self._token is not None
                else:
                    info.endActivity_(self._token)
                    self._token, self.held = None, False
            elif sys.platform == "win32":
                import ctypes

                continuous, system_required = 0x80000000, 0x00000001
                # The state belongs to the calling thread: set and cleared by the same one.
                before = ctypes.windll.kernel32.SetThreadExecutionState(
                    continuous | (system_required if wanted else 0))
                self.held = bool(wanted and before)
        except Exception:   # a system without the call: the job runs all the same
            self.held = False
        return self.held


def _jobs_busy(jobs) -> bool:
    check = getattr(jobs, "any_running", None)
    return (check() if callable(check) else jobs.running()) is not None


def _guard_close(window, jobs, stop: threading.Event) -> None:
    """While a job runs, closing the window asks first, and the computer stays awake."""
    awake = Awake()
    try:
        while not stop.wait(1.0):
            running = False
            with contextlib.suppress(Exception):
                running = _jobs_busy(jobs)
                if window is not None:
                    window.confirm_close = running
            awake.set(running)
    finally:
        awake.set(False)


def main_screen(screens):
    """The screen the window opens on: the main one (its corner is where the desktop's
    coordinates start), else the first; None when there is none to ask."""
    try:
        return next((s for s in screens if s.x == 0 and s.y == 0), screens[0])
    except Exception:
        return None


def window_size(screen) -> tuple[int, int]:
    """The size of the window when it opens: comfortable, and never larger than the screen
    (a small laptop, or a display set to show everything bigger), with room left for the
    system's own bars."""
    try:
        room = (int(screen.width) - SCREEN_MARGIN[0], int(screen.height) - SCREEN_MARGIN[1])
    except Exception:   # no screen to ask (or one that does not say its size)
        return WINDOW
    return tuple(max(least, min(wanted, fits)) for wanted, fits, least in zip(WINDOW, room, MIN_WINDOW))


def _window_title() -> str:
    if not DEMO_ACTIVE:
        return APP
    from . import demo_mode
    from .i18n import t

    mark = (t("seus dados disfarçados · nomes e textos inventados")
            if demo_mode.current_kind() == "disguised" else t("dados de exemplo"))
    return f"{APP} — {mark}"


def _open_window(shell: Shell, url: str, home: Path, jobs, hold=None) -> None:
    import webview

    from . import i18n

    with i18n.using(i18n.preferred()):
        texts = _texts()
        title = _window_title()
    webview.settings["ALLOW_DOWNLOADS"] = True
    try:
        screen = main_screen(webview.screens)
    except Exception:
        screen = None
    width, height = window_size(screen)
    # Windows puts a new window wherever it pleases, part of it off a small screen: there the
    # window is centred on the main screen by name. macOS and Linux centre it by themselves.
    placed = {"screen": screen} if sys.platform == "win32" and screen is not None else {}
    window = webview.create_window(
        title, url, width=width, height=height, min_size=MIN_WINDOW,
        text_select=True, zoomable=True, background_color="#FAF6EF", localization=texts, **placed)
    shell.window = window
    stop = threading.Event()
    threading.Thread(target=_guard_close, args=(window, jobs, stop), daemon=True, name="close-guard").start()
    try:
        webview.start(hold, (window,) if hold else None, localization=texts, private_mode=False,
                      storage_path=str(home / "webview"), debug=bool(os.environ.get("SAUDADE_DEBUG")))
    finally:
        stop.set()
        shell.window = None


def _serve_browser(shell: Shell, url: str, jobs) -> None:
    import webbrowser

    webbrowser.open(url)
    stop = threading.Event()
    threading.Thread(target=_guard_close, args=(None, jobs, stop), daemon=True, name="awake").start()
    try:
        while not shell.leaving.wait(5.0):
            idle = time.monotonic() - shell.seen
            if idle > IDLE_QUIT and not _jobs_busy(jobs):
                break
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


def locale_parts(tag: str) -> tuple[str, str]:
    """("pt", "BR") from "pt-BR", "pt_BR.UTF-8" or "zh-Hans-CN"; "" for what the tag does not say."""
    found = re.match(r"([A-Za-z]{2,3})(?:[-_][A-Za-z]{4})?(?:[-_]([A-Za-z]{2}))?(?![A-Za-z])", tag or "")
    return (found.group(1).lower(), (found.group(2) or "").upper()) if found else ("", "")


def system_locale() -> tuple[str, str]:
    """The language and the country this computer is set to, as its owner chose them in the
    system's settings: ("pt", "BR"). "" where the system does not say. Nothing leaves the
    computer for this."""
    language = country = ""
    try:
        if sys.platform == "darwin":
            from Foundation import NSLocale

            spoken = NSLocale.preferredLanguages()
            language, country = locale_parts(str(spoken[0]) if spoken else "")
            country = str(NSLocale.currentLocale().countryCode() or "").upper() or country
        elif sys.platform == "win32":
            import ctypes
            import locale

            kernel = ctypes.windll.kernel32
            language = locale_parts(locale.windows_locale.get(kernel.GetUserDefaultUILanguage(), ""))[0]
            name = ctypes.create_unicode_buffer(85)
            if kernel.GetUserDefaultLocaleName(name, 85):   # the regional format: the country
                formats = locale_parts(name.value)
                language, country = language or formats[0], formats[1]
    except Exception:   # a system that does not answer here: the environment may still say
        language = country = ""
    if not language:
        for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
            if os.environ.get(name):
                language, country = locale_parts(os.environ[name])
                break
    return language, country


def first_settings(where: tuple[str, str] | None = None) -> dict:
    """The first start on a folder (no preferences file yet): the language and the country of
    the phone numbers follow the computer's own settings, where it says them. From then on
    only the Preferences screen decides. Returns what was written."""
    from . import i18n, settings

    if settings.path().exists():
        return {}
    language, country = system_locale() if where is None else where
    updates: dict = {}
    if language in settings.LANGUAGES:
        updates["language"] = language
        if language not in i18n.offered():   # a language the screens are not written in yet
            updates["interface_language"] = "en"
    elif language:
        updates["language"] = "en"
    if re.fullmatch(r"[A-Z]{2}", country):
        updates["default_region"] = country
    try:
        if updates:
            settings.save(updates)
    except ValueError:
        return {}
    return updates


def start_address(address: str, at: str | None = None) -> str:
    """The address the window opens: the app's own, at a given screen when asked (only a
    screen of the app: `#/…`)."""
    at = os.environ.get(START_ENV, "") if at is None else at
    return address + at if re.fullmatch(r"#/[\w/?=&-]*", at) else address


def run(home: Path, browser: bool = False) -> int:
    """Open the app on `home` (already prepared). Returns the process exit code."""
    from . import db
    from .web import desktop_api, phone_api, server

    key = server.stored_key(server.key_file(db.DB))
    port = running_instance(home, key)
    if port is not None:   # already open: bring that window forward and leave
        _ask(port, key, "/api/desktop/show", post=True)
        return 0
    global SERVED
    first_settings()
    srv = _bind(server)
    SERVED = True
    srv.key = key
    port = srv.server_address[1]
    state = _state_path(home)
    with contextlib.suppress(OSError):
        state.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
    windowed = not browser and _web_view_ready()
    shell = desktop_api.SHELL = Shell("window" if windowed else "browser")
    threading.Thread(target=srv.serve_forever, daemon=True, name="web").start()
    phone_api.DOOR.start()
    print(f"{APP}: 127.0.0.1:{port}, {shell.mode}", flush=True)
    try:
        address = start_address(srv.address())
        if windowed:
            _open_window(shell, address, home, server.JOBS)
        else:
            _serve_browser(shell, address, server.JOBS)
    finally:
        desktop_api.SHELL = None
        phone_api.DOOR.stop()
        with contextlib.suppress(OSError):
            state.unlink()
        srv.shutdown()
        srv.server_close()
    return 0


# ------------------------------------------------------------------ entry points

def _fatal(home: Path | None, error: BaseException) -> None:
    """The app could not start: say so in a window, since there is no terminal to read."""
    import traceback

    traceback.print_exc()
    where = (home / "logs" / "saudade.log") if home else None
    text = f"{APP} could not start ({type(error).__name__})." + (f"\n\nDetails: {where}" if where else "")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, APP, 0x10)
    elif sys.platform == "darwin":
        with contextlib.suppress(Exception):
            import subprocess

            script = 'display alert "{}" message "{}" as critical'.format(
                APP, text.replace("\\", "/").replace('"', "'").replace("\n", " "))
            subprocess.run(["osascript", "-e", script], check=False, timeout=60)


def _workers_start_fresh() -> None:
    """The mail index starts worker processes of this same program. They must start fresh
    (never as a copy of a process that already has a window and server threads), on every
    system alike; `freeze_support` is what lets a packaged program be started as a worker."""
    multiprocessing.freeze_support()
    with contextlib.suppress(RuntimeError):   # already chosen by whoever imported us
        multiprocessing.set_start_method("spawn")


def cli_main(argv: list[str] | None = None) -> None:
    """`saudade --cli …` and the installed `saudade-cli`: every `contacts` command, on the
    app's folder."""
    _workers_start_fresh()
    prepare()
    from . import cli

    cli.main(sys.argv[1:] if argv is None else argv)


def main(argv: list[str] | None = None) -> None:
    _workers_start_fresh()   # first of all: a worker process enters here too
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["--cli"]:
        return cli_main(argv[1:])
    parser = argparse.ArgumentParser(prog="saudade", description="Saudade, in a window of its own.")
    parser.add_argument("--browser", action="store_true", help="open in the default browser instead of a window")
    parser.add_argument("--home", help=f"the folder that keeps the data (default: ${HOME_ENV} or the system's place)")
    parser.add_argument("--demo", action="store_true", help="open on the demonstration folder (<home>/demo)")
    parser.add_argument("--version", action="store_true", help="print the version and leave")
    parser.add_argument("--smoke", action="store_true", help="self-test in a throwaway folder and leave")
    parser.add_argument("--window", action="store_true", help="with --smoke: also open the window and check the page drew")
    parser.add_argument("--hold", type=float, default=0.0, help="with --smoke --window: seconds to keep the window open")
    parser.add_argument("--report", help="with --smoke: write the result as JSON to this file")
    args = parser.parse_args(argv)
    if args.version:
        print(version())
        return
    if args.smoke:
        if sys.stdout is None or sys.stderr is None:   # a windowed program has nowhere to print
            sink = open(f"{args.report}.log" if args.report else os.devnull, "w", buffering=1,
                        encoding="utf-8", errors="replace")
            sys.stdout = sys.stderr = sink
        from . import desktop_smoke

        raise SystemExit(desktop_smoke.run(window=args.window, hold=args.hold, report=args.report))
    home = None
    try:
        home = prepare(args.home, demo=True) if args.demo else prepare(args.home)
        real_home = REAL_HOME or home
        if args.demo and not (home / "data" / "contacts.db").is_file():
            from . import demo_mode

            lang, _ = system_locale()
            demo_mode.build_sample(real_home, lang="en" if lang == "en" else "pt")
            (home / "data").mkdir(parents=True, exist_ok=True)
            (home / "sources").mkdir(parents=True, exist_ok=True)
        # Asked last time, and a part could not be removed then. An app still open on this
        # folder erases it as it closes: this start only brings its window forward.
        if not args.demo and start_over_asked(home) and _open_now(home) is None:
            left = erase(home, patience=10.0)
            if left:
                raise OSError(f"could not erase: {', '.join(left)}")
            home = prepare(home)   # by name: the folder is still the app's own
        if frozen():
            log_to_file(home)
        code = run(home, browser=args.browser)
        switched = consume_switch(real_home) if SERVED else None
        if switched in ("demo", "real"):
            _stop_logging()
            _open_again(real_home, demo=(switched == "demo"), browser=args.browser, allow_unfrozen=True)
        elif SERVED and not args.demo and start_over_asked(home):   # the person asked to erase everything: now, closed
            _stop_logging()
            if not erase(home, patience=10.0):
                _open_again(home)
    except SystemExit:
        raise
    except BaseException as error:  # no terminal to show a traceback in
        _fatal(home, error)
        raise SystemExit(1) from None
    raise SystemExit(code)


if __name__ == "__main__":
    # `python -m contacts.desktop` runs this file under another name: hand over to the one copy
    # the rest of the program imports, so what it knows (which folder is the app's own) is shared.
    from contacts.desktop import main as _main

    _main()
