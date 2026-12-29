"""Self-test of the desktop app: `saudade --smoke`.

Run by the installers' build on each system, against the packaged program, so that a file
left out of the bundle or a library that behaves differently on Windows or macOS fails the
build and never reaches a user. It works in a throwaway folder with invented data only:

  home      the folder is created where the program was pointed
  server    the pages, the fonts and the English catalog are served; the key guards the API
  sqlite    the database engine has full-text search and JSON
  pipeline  the way of the welcome screen, by the pages' own requests: a tiny invented mailbox
            and address book are sent, recognized and put in place, and one job builds the
            map (extraction, the parallel mail index with worker processes, identification,
            the fast update chain)
  examples  the example data a newcomer opens from the first screen: a child process of the
            program builds it in a folder of its own, and the program opens on it, with a key
            of its own, and comes back
  awake     the system agrees to keep the computer awake while a job runs (macOS, Windows)
  locale    the system says its language and country (the first start follows them)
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


def write_sample(folder: Path) -> tuple[Path, Path]:
    """What a new user would have downloaded: a Takeout-shaped zip and an address book, all
    invented. Returns the two files."""
    parts, gm = [], 100
    for round_ in range(3):
        for name, address in PEOPLE:
            gm += 1
            parts.append(_message(gm, "Inbox", f"{name} <{address}>", OWNER, 1 + round_ * 7, f"hello {round_}"))
            gm += 1
            parts.append(_message(gm, "Sent", f"Dona Exemplo <{OWNER}>", f"{name} <{address}>", 2 + round_ * 7,
                                  f"Re: hello {round_}"))
    folder.mkdir(parents=True, exist_ok=True)
    mail = folder / "takeout-smoke.zip"
    with zipfile.ZipFile(mail, "w") as z:
        z.writestr("Takeout/Mail/All mail Including Spam and Trash.mbox", b"".join(parts))
    cards_parts = []
    for idx_p, (name, address) in enumerate(PEOPLE):
        extra = ""
        if idx_p == 0:
            extra = "TEL;TYPE=CELL:+1 415 555 0101\nADR;TYPE=HOME:;;1 Rua Falsa;Lisboa;;;Portugal\n"
        elif idx_p == 1:
            extra = "TEL;TYPE=CELL:+1 415 555 0102\n"
        cards_parts.append(
            f"BEGIN:VCARD\nVERSION:3.0\nFN:{name}\nN:{name.split()[1]};{name.split()[0]};;;\n"
            f"EMAIL;TYPE=INTERNET:{address}\n{extra}END:VCARD\n"
        )
    book = folder / "contacts.vcf"
    book.write_text("".join(cards_parts), encoding="utf-8", newline="\n")
    return mail, book


def _call(method: str, url: str, key: str, body: bytes | dict | None = None) -> tuple[int, dict]:
    """A request as the page makes it: the key, the page's own origin, JSON back."""
    origin = "/".join(url.split("/", 3)[:3])
    headers = {"X-Contatos-Key": key, "Origin": origin}
    if isinstance(body, dict):
        body, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            return error.code, json.loads(raw or b"{}")
        except ValueError:
            return error.code, {}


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


def _check_locale() -> str:
    """The system says which language and country it is set to (the first start follows them)."""
    from . import desktop

    language, country = desktop.system_locale()
    if desktop.frozen() and sys.platform in ("darwin", "win32"):   # the packaged app carries what asks
        assert language, "the system did not say its language"
    return f"{language or '?'}-{country or '?'}"


def _check_awake() -> str:
    """The system agrees to keep the computer awake while a job runs, and lets go after."""
    from . import desktop

    awake = desktop.Awake()
    held = awake.set(True)
    released = not awake.set(False)
    if desktop.frozen() and sys.platform in ("darwin", "win32"):   # the packaged app carries what asks
        assert held and released, f"held {held}, released {released}"
    assert released, "the request was not let go"
    return "held and let go" if held else "not held here"


def _check_pipeline(home: Path, base: str, key: str) -> str:
    """The way of the welcome screen, through the same requests the pages make: the files are
    sent, recognized and put in place, and one job builds the map."""
    import phonenumbers
    from phonenumbers import geocoder

    from . import db, places

    # Verify offline phonenumbers.geodata + embedded placedata inside the frozen bundle
    geo_desc = geocoder.description_for_number(phonenumbers.parse("+14155550101", None), "en")
    assert "San Francisco" in geo_desc, f"phonenumbers.geocoder lazy geodata missing: {geo_desc!r}"
    lis = places.resolve("Lisboa")
    assert lis is not None and lis.country == "PT" and lis.city == "Lisbon", f"placedata missing: {lis!r}"

    status, meta = _call("GET", base + "/api/meta", key)
    assert status == 200 and meta["setup"]["first_run"], "an empty folder is not seen as a first run"
    mail, book = write_sample(home / "downloads")
    for file, kind in ((mail, "gmail"), (book, "contacts")):
        status, sent = _call("PUT", f"{base}/api/intake/upload?name={file.name}&hint={kind}", key, file.read_bytes())
        assert status == 200 and sent.get("ok") and sent.get("kind") == kind, \
            f"{file.name} was not recognized: {status} {sent.get('kind')} {sent.get('reason') or sent.get('code')}"
        status, placed = _call("POST", base + "/api/intake/accept", key, {"id": sent["id"]})
        assert status == 200 and placed.get("ok"), f"{file.name} was not put in place: {status} {placed.get('code')}"
    status, started = _call("POST", base + "/api/intake/build", key, {"email": OWNER})
    assert status == 200 and started.get("job"), f"the map did not start: {status} {started.get('code')}"
    assert started["steps"][:3] == ["extrair", "indexar", "identificar"], f"steps: {started.get('steps')}"
    job = _wait_job(base, key, started["job"], 15, "building the map")
    assert job.get("status") == "done", f"building the map failed: {job.get('error')}"
    con = db.connect()
    try:
        messages = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally:
        con.close()
    assert messages == 6 * len(PEOPLE), f"{messages} messages indexed"
    status, listed = _call("GET", base + "/api/people", key)
    total = listed.get("total", len(listed.get("people", ())))
    assert status == 200 and total >= len(PEOPLE), f"/api/people: {status}, {total} people"
    status, pl_data = _call("GET", base + "/api/places", key)
    assert status == 200 and pl_data.get("with_place", 0) >= 2, f"/api/places: {status} {pl_data}"
    status, world = _call("GET", base + "/api/places/world", key)
    assert status == 200 and len(world.get("countries") or ()) >= 170, f"/api/places/world: {status}"
    status, meta = _call("GET", base + "/api/meta", key)
    assert status == 200 and not meta["setup"]["first_run"], "still a first run after the map was built"
    return f"{messages} messages, {total} people"


def _wait_job(base: str, key: str, job_id: str, minutes: int, what: str) -> dict:
    deadline = time.monotonic() + minutes * 60
    while True:
        status, job = _call("GET", f"{base}/api/jobs/{job_id}", key)
        if status != 200 or job.get("status") != "running":
            return job
        assert time.monotonic() < deadline, f"{what} was still running after {minutes} minutes ({job.get('detail')})"
        time.sleep(0.5)


def _check_examples_built(home: Path, base: str, key: str) -> str:
    """The button "open with example data", by the pages' own requests: a child process of
    the program builds the invented base in `<home>/demo`, and the person's base is as it was."""
    from . import db

    con = db.connect()
    try:
        mine = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally:
        con.close()
    status, started = _call("POST", base + "/api/demo/build", key, {"kind": "sample"})
    assert status == 200 and started.get("job"), f"the example data did not start: {status} {started.get('code')}"
    job = _wait_job(base, key, started["job"], 15, "building the example data")
    assert job.get("status") == "done", f"building the example data failed: {job.get('error')}"
    status, state = _call("GET", base + "/api/demo", key)
    assert status == 200 and (state.get("built") or {}).get("kind") == "sample" and not state.get("active"), \
        f"/api/demo after the build: {status} {state.get('built')} active={state.get('active')}"
    demo_db = home / "demo" / "data" / "contacts.db"
    assert demo_db.is_file(), "the example base is not in its folder"
    con = sqlite3.connect(f"file:{demo_db.as_posix()}?mode=ro", uri=True)
    try:
        people = con.execute("SELECT COUNT(*) FROM people").fetchone()[0]
        stories = con.execute("SELECT COUNT(*) FROM person_story").fetchone()[0]
    finally:
        con.close()
    assert people > 100 and stories > 10, f"{people} people and {stories} stories in the example base"
    con = db.connect()
    try:
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == mine, "the person's base changed"
    finally:
        con.close()
    return f"{people} invented people, {stories} stories"


def _check_examples_open(home: Path, real_key: str) -> str:
    """The way to the examples and back, as the app does it when it reopens: the note is read,
    the program points at `<home>/demo`, the pages say so, and the two keys open one base each."""
    from . import desktop, paths
    from .web import server

    desktop.ask_switch(home, "demo")
    assert desktop.consume_switch(home) == "demo" and desktop.consume_switch(home) is None, "the note was not read once"
    # The app reopens in a new process, pointed at the examples before anything is loaded; this
    # test stays in its own, so it moves the loaded program there, and back.
    paths.activate_root(home / "demo", demo=True, real_root=home)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        assert Path(paths.ROOT).resolve() == (home / "demo").resolve(), "the program is not pointed at the examples"
        assert srv.key != real_key, "the examples share the key of the person's base"
        status, _ = _call("GET", base + "/api/meta", real_key)
        assert status == 401, f"the key of the person's base opened the examples: {status}"
        status, meta = _call("GET", base + "/api/meta", srv.key)
        demo = meta.get("demo") or {}
        assert status == 200 and demo.get("active") and demo.get("kind") == "sample", f"/api/meta: {status} {meta.get('demo')}"
        status, listed = _call("GET", base + "/api/people", srv.key)
        total = listed.get("total", len(listed.get("people", ())))
        assert status == 200 and total > 100, f"/api/people in the examples: {status}, {total} people"
        status, ex_places = _call("GET", base + "/api/places", srv.key)
        assert status == 200 and ex_places.get("with_place", 0) >= 30 and len(ex_places.get("countries") or ()) >= 5, \
            f"/api/places in the examples: {status} {ex_places.get('with_place')}"
        status, refused = _call("POST", base + "/api/intake/build", srv.key, {"email": OWNER})
        assert status == 400 and refused.get("code") == "demo_mode", \
            f"the examples accepted an import: {status} {refused.get('code')}"
    finally:
        srv.shutdown()
        srv.server_close()
        paths.activate_root(home, demo=False)
    assert Path(paths.ROOT).resolve() == home.resolve(), "the program did not come back to the person's folder"
    return f"{total} people behind a key of their own; back on the person's folder"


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


def _check_start_over(home: Path) -> str:
    """Erase everything and start over: after the app was really used here (a database written
    and read, the server closed), every part it keeps goes, by this system's rules for files in
    use, and a file of the person's own stays."""
    from . import desktop

    for part in ("logs", "webview"):
        (home / part).mkdir(exist_ok=True)
        (home / part / "kept-by-the-app.txt").write_text("x", encoding="utf-8")
    (home / "my-notes.txt").write_text("the person's own", encoding="utf-8")
    assert (home / "data" / "contacts.db").is_file(), "there was no database to erase"
    desktop.ask_start_over(home)
    left = desktop.erase(home, patience=15.0)
    assert not left, f"could not remove: {', '.join(left)}"
    there = sorted(p.name for p in home.iterdir())
    assert not set(there) & set(desktop.OWN_PARTS), f"left in the folder: {there}"
    assert "my-notes.txt" in there and "downloads" in there, f"more than the app's own went: {there}"
    return "the app's parts went; the person's own files stayed"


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
            built = check("pipeline", _check_pipeline, home, base, srv.key)
            examples = built and check("examples", _check_examples_built, home, base, srv.key)
            check("awake", _check_awake)
            check("locale", _check_locale)
            if window:
                check("window", _check_window, srv.address(), hold, Path(f"{report}.drawn") if report else None)
            real_key = srv.key
            srv.shutdown()
            srv.server_close()
            srv = None
            if examples:
                check("examples open", _check_examples_open, home, real_key)
            check("start over", _check_start_over, home)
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
