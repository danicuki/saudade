"""The desktop app (contacts.desktop): where it keeps the user's data on each system, one
instance per folder, and what the pages may ask of it. Every name and address is made up."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from contacts import desktop
from contacts.web import desktop_api, server
from test_web import KEYS, call, start_server


# ------------------------------------------------------------------ the user's folder

def test_the_data_folder_is_where_each_system_keeps_an_apps_data():
    home = Path("/casa/ana")
    assert desktop.home_dir("darwin", {}, home) == home / "Library" / "Application Support" / "Saudade"
    assert desktop.home_dir("win32", {"LOCALAPPDATA": "/perfil/local"}, home) == Path("/perfil/local") / "Saudade"
    assert desktop.home_dir("win32", {}, home) == home / "AppData" / "Local" / "Saudade"
    assert desktop.home_dir("linux", {}, home) == home / ".local" / "share" / "saudade"
    assert desktop.home_dir("linux", {"XDG_DATA_HOME": "/dados"}, home) == Path("/dados") / "saudade"
    # The user's own choice wins on every system.
    for system in ("darwin", "win32", "linux"):
        assert desktop.home_dir(system, {"SAUDADE_HOME": "/disco/saudade", "LOCALAPPDATA": "/x"}, home) == Path("/disco/saudade")


def test_the_folder_is_chosen_before_anything_reads_it(tmp_path, monkeypatch):
    """`paths` is read once, at import: pointing the program elsewhere after that would leave
    half of it on the old folder, so it is refused rather than done by halves."""
    from contacts import paths

    monkeypatch.setenv("CONTACTS_ROOT", os.environ.get("CONTACTS_ROOT", ""))   # restored after the test
    with pytest.raises(RuntimeError):
        desktop.prepare(tmp_path / "outra")
    assert not (tmp_path / "outra").exists()
    # The folder the program already uses is accepted, and gets its two subfolders.
    monkeypatch.setattr(paths, "ROOT", tmp_path / "casa")
    home = desktop.prepare(tmp_path / "casa")
    assert home == (tmp_path / "casa").resolve() and os.environ["CONTACTS_ROOT"] == str(home)
    assert (home / "data").is_dir() and (home / "sources").is_dir()


# ------------------------------------------------------------------ what the pages may ask

class FakeShell:
    mode = "window"

    def __init__(self):
        self.shown = self.left = 0

    def touch(self):
        pass

    def show(self):
        self.shown += 1

    def quit(self):
        self.left += 1


@pytest.fixture()
def app(tmp_path, monkeypatch):
    """A server as the desktop app runs it: with a shell, and with nothing really opened."""
    from contacts import db, paths

    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    monkeypatch.setattr(paths, "DB", tmp_path / "data" / "contacts.db")
    (tmp_path / "data").mkdir()
    opened = []
    monkeypatch.setattr(desktop_api, "_launch", opened.append)
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr(desktop_api, "downloads_dir", lambda: downloads)
    shell = FakeShell()
    monkeypatch.setattr(desktop_api, "SHELL", shell)
    srv, base = start_server()
    yield {"base": base, "srv": srv, "shell": shell, "opened": opened, "downloads": downloads, "home": tmp_path}
    srv.shutdown()
    srv.server_close()


def test_outside_the_app_no_page_can_open_or_save_anything(app, monkeypatch):
    """`contacts web` seen from another computer must never make this machine open a program."""
    monkeypatch.setattr(desktop_api, "SHELL", None)
    base = app["base"]
    assert call(base, "/api/desktop/ping")[0] == 404
    for path, body in (("/api/desktop/open", {"url": "https://site.example/"}),
                       ("/api/desktop/save", {"name": "lista.csv", "text": "a"}),
                       ("/api/desktop/show", {}), ("/api/desktop/quit", {}), ("/api/desktop/reveal", {})):
        assert call(base, path, body)[0] == 404, path
    assert app["opened"] == [] and list(app["downloads"].iterdir()) == []
    assert call(base, "/api/meta")[2]["desktop"] is None


def test_the_pages_know_they_are_inside_the_app_and_can_bring_it_forward(app):
    base = app["base"]
    assert call(base, "/api/meta")[2]["desktop"] == {"mode": "window"}
    assert call(base, "/api/desktop/ping")[2] == {"app": "saudade", "mode": "window"}
    assert call(base, "/api/desktop/show", {})[2]["ok"] is True and app["shell"].shown == 1
    assert call(base, "/api/desktop/quit", {})[2]["ok"] is True and app["shell"].left == 1
    # Like every route: not without the key.
    assert call(base, "/api/desktop/ping", key=False)[0] == 401
    assert call(base, "/api/desktop/quit", {}, key=False)[0] == 401 and app["shell"].left == 1


def test_a_link_opens_in_the_users_programs_only_when_it_is_a_link(app):
    base = app["base"]
    for url in ("https://site.example/pagina?a=1", "http://site.example/", "mailto:ana@mail.example?subject=Oi",
                "tel:+000000000", "sms:+000000000", "whatsapp://send?phone=000", "sgnl://signal.me/#p/000",
                "tg://resolve?domain=exemplo"):
        assert call(base, "/api/desktop/open", {"url": url})[0] == 200, url
    assert len(app["opened"]) == 8 and app["opened"][0] == "https://site.example/pagina?a=1"
    # A program, a local file, a network share, a script: refused, and nothing is launched.
    for url in ("file:///etc/passwd", "javascript:alert(1)", "smb://servidor/pasta", "ms-msdt:id", "calc.exe",
                "C:\\Windows\\System32\\calc.exe", "/usr/bin/true", "https://", "", "https://site.example/ a",
                "https://site.example/\nx", "x" * 9000, None, 7):
        status, _, payload = call(base, "/api/desktop/open", {"url": url})
        assert status == 400 and payload["code"] in ("scheme", "invalid_param"), url
    assert len(app["opened"]) == 8


def test_a_file_is_saved_in_downloads_under_a_plain_name_and_never_over_another(app):
    base, downloads = app["base"], app["downloads"]
    status, _, saved = call(base, "/api/desktop/save", {"name": "lista.csv", "text": "nome\nAna Exemplo\n"})
    assert status == 200 and saved == {"ok": True, "name": "lista.csv", "folder": "Downloads"}
    assert (downloads / "lista.csv").read_text(encoding="utf-8") == "nome\nAna Exemplo\n"
    # The same name again: a second file, the first untouched.
    assert call(base, "/api/desktop/save", {"name": "lista.csv", "text": "outra"})[2]["name"] == "lista (2).csv"
    assert (downloads / "lista.csv").read_text(encoding="utf-8") == "nome\nAna Exemplo\n"
    # A name that tries to leave the folder, or that a system reserves, is made plain.
    for hostile in ("../../fora.csv", "..\\..\\fora.csv", "/etc/cron.d/x", "CON", "nul.csv", "a\x00b.csv", "", "...", None):
        name = call(base, "/api/desktop/save", {"name": hostile, "text": "x"})[2]["name"]
        assert (downloads / name).is_file() and "/" not in name and "\\" not in name and not name.startswith(".")
        assert name.split(".")[0].lower() not in ("con", "nul")
    assert {p.parent for p in app["home"].rglob("*") if p.is_file() and "fora" in p.name} <= {downloads}
    assert call(base, "/api/desktop/save", {"name": "x.csv"})[0] == 400


def test_the_apps_folder_is_shown_without_taking_a_path_from_the_page(app):
    from contacts import paths

    assert call(app["base"], "/api/desktop/reveal", {"path": "/etc"})[0] == 200
    assert app["opened"] == [str(paths.ROOT)]


# ------------------------------------------------------------------ one instance per folder

def test_a_second_start_finds_the_app_already_open_on_the_same_folder(app):
    home, base = app["home"], app["base"]
    port, key = int(base.rsplit(":", 1)[1]), KEYS[base]
    assert desktop.running_instance(home, key) is None            # nothing says an app is open
    (home / "data" / desktop.STATE_FILE).write_text(json.dumps({"port": port, "pid": 1}))
    assert desktop.running_instance(home, key) == port
    assert desktop._ask(port, key, "/api/desktop/show", post=True) == {"app": "saudade", "ok": True}
    assert app["shell"].shown == 1
    # Another folder's key, a note left by an app that is gone, a note that is not one: no instance.
    assert desktop.running_instance(home, "x" * 43) is None
    app["srv"].shutdown()
    app["srv"].server_close()
    assert desktop.running_instance(home, key) is None
    (home / "data" / desktop.STATE_FILE).write_text("isto não é json")
    assert desktop.running_instance(home, key) is None


def test_the_key_file_is_reused_where_there_are_no_permission_bits(tmp_path, monkeypatch):
    """Windows: no owner id, and every file looks readable by all. The key in the user's own
    profile is still reused, so the open window survives a restart of the program."""
    path = tmp_path / "contacts.db.web.key"
    first = server.stored_key(path)
    path.chmod(0o644)
    if os.name != "nt":
        assert server.stored_key(path) != first      # Unix: a key others can read is replaced
    kept = server.stored_key(path)
    path.chmod(0o644)
    monkeypatch.setattr(server, "WINDOWS", True)
    monkeypatch.delattr(server.os, "getuid", raising=False)
    assert server.stored_key(path) == kept


def test_the_window_asks_before_closing_only_while_a_job_runs():
    class Window:
        confirm_close = False

    class Jobs:
        busy = None

        def running(self):
            return self.busy

    window, jobs, stop = Window(), Jobs(), threading.Event()
    thread = threading.Thread(target=desktop._guard_close, args=(window, jobs, stop), daemon=True)
    thread.start()
    try:
        jobs.busy = {"label": "importando"}
        for _ in range(60):
            if window.confirm_close:
                break
            stop.wait(0.1)
        assert window.confirm_close is True
        jobs.busy = None
        for _ in range(60):
            if not window.confirm_close:
                break
            stop.wait(0.1)
        assert window.confirm_close is False
    finally:
        stop.set()
        thread.join(5)


# ------------------------------------------------------------------ the self-test the installers run

def test_the_self_test_passes_from_a_clean_process(tmp_path):
    """`saudade --smoke`: an invented mailbox and address book through the whole fast chain,
    with the mail index's real worker processes, in a folder of its own."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CONTACTS_", "SAUDADE_"))}
    env["PYTHONUTF8"] = "1"
    report = tmp_path / "report.json"
    done = subprocess.run([sys.executable, "-m", "contacts.desktop", "--smoke", "--report", str(report)],
                          env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    result = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
    failed = [c for c in result.get("checks", []) if not c["ok"]]
    assert done.returncode == 0 and result.get("ok") and not failed, (failed, done.stdout[-1500:], done.stderr[-1500:])
    assert [c["name"] for c in result["checks"]] == ["home", "server", "sqlite", "pipeline", "awake", "locale"]


def test_the_window_fits_the_screen_it_opens_on():
    from types import SimpleNamespace as Screen

    from contacts import desktop

    assert desktop.window_size(Screen(width=2560, height=1440)) == desktop.WINDOW
    small = desktop.window_size(Screen(width=1280, height=720))   # a common laptop, shown at 150%
    assert small[0] < 1280 and small[1] < 720
    assert desktop.window_size(Screen(width=300, height=200)) == desktop.MIN_WINDOW
    for nothing in (None, Screen()):
        assert desktop.window_size(nothing) == desktop.WINDOW

    second, main = Screen(x=-1920, y=0, width=1920, height=1080), Screen(x=0, y=0, width=1280, height=720)
    assert desktop.main_screen([second, main]) is main      # the main one, wherever it is listed
    assert desktop.main_screen([second]) is second
    assert desktop.main_screen([]) is None and desktop.main_screen(None) is None


def test_starting_the_server_asks_no_name_service(monkeypatch):
    """Looking up the name of 127.0.0.1 makes macOS ask the user for the local-network
    permission (and wait for the answer). The server never needs that name."""
    import socket

    from contacts.web import server

    def asked(*_a, **_k):
        raise AssertionError("the server asked the system's name service")

    for lookup in ("getfqdn", "gethostbyaddr", "gethostbyname", "gethostbyname_ex", "getaddrinfo", "getnameinfo"):
        monkeypatch.setattr(socket, lookup, asked)
    srv = server.make_server(0)
    try:
        assert srv.server_name == "127.0.0.1" and srv.server_port == srv.server_address[1]
        assert srv.address().startswith(f"http://127.0.0.1:{srv.server_port}/")
    finally:
        srv.server_close()


def test_the_window_opens_at_a_screen_of_the_app_only():
    from contacts import desktop

    home = "http://127.0.0.1:47650/?t=abc"
    assert desktop.start_address(home, "") == home
    assert desktop.start_address(home, "#/welcome?step=2") == home + "#/welcome?step=2"
    for elsewhere in ("https://outside.example/", "//outside.example", "#/x\"><script>", "javascript:1", "/api/desktop/quit"):
        assert desktop.start_address(home, elsewhere) == home


def test_staying_awake_is_asked_only_while_wanted_and_never_fails():
    from contacts import desktop

    awake = desktop.Awake()
    assert awake.set(False) is False          # nothing held, nothing asked
    awake.set(True)                           # the answer depends on the system
    assert awake.set(False) is False and awake._token is None

    # the watcher works with no window (browser mode) and lets go when it stops
    class Jobs:
        def running(self):
            return {"label": "importando"}

    stop = threading.Event()
    thread = threading.Thread(target=desktop._guard_close, args=(None, Jobs(), stop), daemon=True)
    thread.start()
    stop.wait(1.3)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


def test_the_first_start_follows_the_computers_language_and_country(tmp_path, monkeypatch):
    from contacts import desktop, paths, settings

    assert desktop.locale_parts("pt-BR") == ("pt", "BR")
    assert desktop.locale_parts("en_US.UTF-8") == ("en", "US")
    assert desktop.locale_parts("zh-Hans-CN") == ("zh", "CN")
    assert desktop.locale_parts("es") == ("es", "")
    assert desktop.locale_parts("C") == ("", "") and desktop.locale_parts("") == ("", "")
    language, country = desktop.system_locale()   # whatever this machine says: only its shape
    assert isinstance(language, str) and (country == "" or (len(country) == 2 and country.isupper()))

    def fresh(name: str) -> None:
        monkeypatch.setattr(paths, "CONFIG", tmp_path / name)

    fresh("english.json")
    assert desktop.first_settings(("en", "US")) == {"language": "en", "default_region": "US"}
    assert settings.get("language") == "en" and settings.get("default_region") == "US"
    # the file exists now: the next start changes nothing, whatever the system says
    assert desktop.first_settings(("pt", "BR")) == {}
    assert settings.get("language") == "en"

    fresh("french.json")     # a language people write in, with screens not written in it yet
    assert desktop.first_settings(("fr", "FR")) == {"language": "fr", "interface_language": "en", "default_region": "FR"}
    fresh("japanese.json")   # neither: English is the wider guess
    assert desktop.first_settings(("ja", "JP")) == {"language": "en", "default_region": "JP"}
    fresh("silent.json")     # a system that says nothing: the defaults stand, nothing is written
    assert desktop.first_settings(("", "")) == {} and not (tmp_path / "silent.json").exists()


def test_another_programs_database_opens_read_only_whatever_its_folder_is_called(tmp_path):
    """A Windows profile carries its owner's name: a space, an accent, `#` or `%` in the path
    must not stop a messenger's database from being read."""
    import sqlite3

    from contacts import db

    folder = tmp_path / "José #1 50% & amigos"
    folder.mkdir()
    file = folder / "Chat Storage.sqlite"
    con = sqlite3.connect(file)
    con.execute("CREATE TABLE t (n)")
    con.execute("INSERT INTO t VALUES (7)")
    con.commit()
    con.close()

    ro = db.read_only(file)
    try:
        assert ro.execute("SELECT n FROM t").fetchone()[0] == 7
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO t VALUES (8)")
    finally:
        ro.close()
    with pytest.raises(sqlite3.OperationalError):   # read-only never creates a missing file
        db.read_only(folder / "missing.sqlite").execute("SELECT 1")
    assert not (folder / "missing.sqlite").exists()
