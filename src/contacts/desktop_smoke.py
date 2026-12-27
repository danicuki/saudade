"""Self-test of the desktop app: `saudade --smoke`.

Run by the installers' build on each system, against the packaged program, so that a file
left out of the bundle or a library that behaves differently on Windows or macOS fails the
build and never reaches a user. It works in a throwaway folder with invented data only:

  home      the folder is created where the program was pointed
  server    the pages, the fonts and the English catalog are served; the key guards the API
  sqlite    the database engine has full-text search and JSON
  pipeline  a tiny invented mailbox and address book go through extraction, the parallel
            mail index (worker processes), identification and the fast update chain
  window    (--window) the native window opens and the page draws its navigation

Prints one line per check and returns 0 only when every check passed.
"""

from __future__ import annotations

import json
import platform
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

OWNER = "dona@saudade.example"
PEOPLE = (("Ana Exemplo", "ana@mail.example"), ("Beto Exemplo", "beto@mail.example"),
          ("Caio Exemplo", "caio@mail.example"))


def _message(gm: int, labels: str, sender: str, to: str, day: int, subject: str) -> bytes:
    return (f"From {gm}@xxx Thu Dec 02 15:01:35 +0000 2021\nX-Gmail-Labels: {labels}\n"
            f"Date: Mon, {day:02d} Mar 2021 10:30:00 +0000\nMessage-ID: <smoke-{gm}@mail.example>\n"
            f"From: {sender}\nTo: {to}\nSubject: {subject}\n\nInvented text for the self-test.\n\n").encode()


def write_sample(home: Path) -> None:
    """A Takeout-shaped zip, an address book and the owner's address, all invented."""
    parts, gm = [], 1700000000000000000
    for round_ in range(3):
        for name, address in PEOPLE:
            gm += 1
            parts.append(_message(gm, "Inbox", f"{name} <{address}>", OWNER, 1 + round_ * 7, f"hello {round_}"))
            gm += 1
            parts.append(_message(gm, "Sent", f"Dona Exemplo <{OWNER}>", f"{name} <{address}>", 2 + round_ * 7,
                                  f"Re: hello {round_}"))
    takeout = home / "data" / "takeout"
    takeout.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(takeout / "takeout-smoke.zip", "w") as z:
        z.writestr("Takeout/Mail/All mail Including Spam and Trash.mbox", b"".join(parts))
    book = home / "sources" / "contacts"
    book.mkdir(parents=True, exist_ok=True)
    cards = "".join(f"BEGIN:VCARD\nVERSION:3.0\nFN:{name}\nN:{name.split()[1]};{name.split()[0]};;;\n"
                    f"EMAIL;TYPE=INTERNET:{address}\nEND:VCARD\n" for name, address in PEOPLE)
    (book / "smoke.vcf").write_text(cards, encoding="utf-8")
    (home / "data" / "config.json").write_text(json.dumps({"me": [OWNER]}), encoding="utf-8")


def _get(url: str, key: str | None = None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers={"X-Contatos-Key": key} if key else {})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _check_server(base: str, key: str) -> str:
    for path in ("/", "/static/app.js", "/static/lib.js", "/static/styles.css", "/static/icon.svg"):
        status, body = _get(base + path)
        assert status == 200 and body, f"{path}: {status}"
    status, body = _get(base + "/api/i18n?lang=en")
    catalog = json.loads(body)["catalog"]
    assert status == 200 and len(catalog) > 500, f"English catalog: {len(catalog)} entries"
    status, _ = _get(base + "/api/meta")
    assert status == 401, f"the API answered without the key: {status}"
    status, body = _get(base + "/api/meta", key)
    assert status == 200 and json.loads(body).get("roles"), f"/api/meta: {status}"
    return f"{len(catalog)} catalog entries"


def _check_sqlite() -> str:
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE VIRTUAL TABLE probe USING fts5(text)")
        con.execute("INSERT INTO probe VALUES ('uma palavra')")
        assert con.execute("SELECT COUNT(*) FROM probe WHERE probe MATCH 'palavra'").fetchone()[0] == 1
        assert con.execute("""SELECT json_extract('{"a": 7}', '$.a')""").fetchone()[0] == 7
    finally:
        con.close()
    return sqlite3.sqlite_version


def _check_pipeline(home: Path, base: str, key: str) -> str:
    from . import cli, db
    from .web import updates_api

    write_sample(home)
    for command in (["extract"], ["ingest"], ["identify"]):
        cli.main(command)
    con = db.connect()
    try:
        messages = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        assert messages == 6 * len(PEOPLE), f"{messages} messages indexed"
        updates_api.run_step(con, "atualizar_rapido")
        con.commit()
    finally:
        con.close()
    status, body = _get(base + "/api/people", key)
    listed = json.loads(body)
    total = listed.get("total", len(listed.get("people", ())))
    assert status == 200 and total >= len(PEOPLE), f"/api/people: {status}, {total} people"
    return f"{messages} messages, {total} people"


def _check_window(url: str, hold: float, drawn_note: Path | None = None) -> str:
    """The native window opens the pages and they start: seen from the server, since the
    pages' security policy (rightly) refuses scripts pushed in from outside. The window's
    requests carry the cookie its first visit received; this test's own carry the header."""
    import webview

    from .web import server

    asked: set[str] = set()
    plain_api = server.Handler._api

    def watched_api(self, method, path, body):
        if self.headers.get("Cookie"):
            asked.add(path)
        return plain_api(self, method, path, body)

    drawn = {"/api/meta", "/api/home"}   # the app started, then the first screen asked for its data
    seen: dict = {}
    window = webview.create_window("Saudade", url, width=1280, height=860, text_select=True)

    def watch(window) -> None:
        try:
            seen["loaded"] = bool(window.events.loaded.wait(60))
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not drawn <= asked:
                time.sleep(0.25)
            seen["renderer"] = webview.renderer
            if drawn_note is not None and drawn <= asked:   # whoever is watching can take a picture now
                drawn_note.write_text("drawn", encoding="utf-8")
            if hold > 0:
                time.sleep(hold)
        finally:
            window.destroy()

    server.Handler._api = watched_api
    try:
        webview.start(watch, (window,), private_mode=True)
    finally:
        server.Handler._api = plain_api
    assert seen.get("loaded"), "the page never finished loading"
    assert drawn <= asked, f"the pages did not start: they asked only for {sorted(asked)}"
    return f"{seen.get('renderer')}, the pages asked for {len(asked)} things"


def run(window: bool = False, hold: float = 0.0, report: str | None = None) -> int:
    from . import desktop
    from .i18n import t

    checks: list[dict] = []

    def check(name: str, fn, *args) -> bool:
        started = time.monotonic()
        try:
            detail, ok = fn(*args), True
        except BaseException as error:  # SystemExit from a command too: a failed check, not a crash
            import traceback

            traceback.print_exc()
            detail, ok = f"{type(error).__name__}: {error}"[:300], False
        checks.append({"name": name, "ok": ok, "detail": detail, "seconds": round(time.monotonic() - started, 1)})
        print(f"{t('ok') if ok else t('FALHOU')} {name}: {detail}", flush=True)
        return ok

    home = Path(tempfile.mkdtemp(prefix="saudade-smoke-"))
    srv = None
    try:
        def at_home() -> str:
            desktop.prepare(home)
            from . import paths

            assert Path(paths.ROOT).resolve() == home.resolve(), "the program is not pointed at the test folder"
            return "a throwaway folder"

        if check("home", at_home):
            from .web import server

            srv = server.make_server(0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            check("server", _check_server, base, srv.key)
            check("sqlite", _check_sqlite)
            check("pipeline", _check_pipeline, home, base, srv.key)
            if window:
                check("window", _check_window, srv.address(), hold, Path(f"{report}.drawn") if report else None)
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        shutil.rmtree(home, ignore_errors=True)
    ok = bool(checks) and all(c["ok"] for c in checks)
    result = {"ok": ok, "checks": checks, "version": desktop.version(), "frozen": desktop.frozen(),
              "python": platform.python_version(), "system": f"{platform.system()} {platform.release()}",
              "machine": platform.machine(), "executable": Path(sys.executable).name}
    if report:
        Path(report).write_text(json.dumps(result, indent=2), encoding="utf-8")
    passed = sum(c["ok"] for c in checks)
    print(t("Autoteste passou: {passed} de {total} verificações", passed=passed, total=len(checks)) if ok
          else t("Autoteste FALHOU: {passed} de {total} verificações", passed=passed, total=len(checks)), flush=True)
    return 0 if ok else 1
