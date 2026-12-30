"""Checks a built app the way a user meets it. Run by the installers' build on each system:

    python packaging/check_app.py <the app's program> <folder for the results>

1. The self-test (`--smoke --window`): invented data through the whole fast chain inside the
   packaged program, then the native window opens on it. A picture of the screen is taken
   while the window is up (window.png).
2. A plain start on an empty folder: the app comes up on the welcome guide (first-run-alone.png),
   a second start finds it and leaves (first-run.png), and the app closes when asked.
3. A start at the guide's "your data" step, for its picture in the real window (welcome-data.png).
4. "Erase everything and start over", asked the way the Preferences screen asks: the app
   closes, what it kept in its folder is gone, a file of the person's own is still there, and
   the app opens again by itself as on its first day (start-over.png).

Exit code 0 only when all of it worked. Standard library only.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def screenshot(path: Path) -> None:
    """Best effort: a picture helps a person judge the window; its absence fails nothing."""
    try:
        if sys.platform == "darwin":
            subprocess.run(["screencapture", "-x", str(path)], check=False, timeout=60)
        elif sys.platform == "win32":
            script = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                      "$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds;"
                      "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
                      "$g=[System.Drawing.Graphics]::FromImage($i);"
                      "$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
                      f"$i.Save('{path}')")
            subprocess.run(["powershell", "-NoProfile", "-Command", script], check=False, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"no picture: {type(error).__name__}")


def wait_for(path: Path, seconds: float, process: subprocess.Popen | None = None) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return True
        if process is not None and process.poll() is not None:
            return path.exists()
        time.sleep(0.5)
    return False


def self_test(app: str, out: Path) -> bool:
    report = out / "smoke.json"
    process = subprocess.Popen([app, "--smoke", "--window", "--hold", "16", "--report", str(report)])
    if wait_for(Path(str(report) + ".drawn"), 600, process):
        time.sleep(3)   # let the first screen finish drawing
        screenshot(out / "window.png")
        time.sleep(9)   # anything the system asks late (a permission) shows by now
        screenshot(out / "window-late.png")
    try:
        code = process.wait(timeout=600)
    except subprocess.TimeoutExpired:
        process.kill()
        print("self-test: did not finish")
        return False
    log = Path(str(report) + ".log")
    if log.is_file():
        print(log.read_text(encoding="utf-8", errors="replace")[-6000:])
    result = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
    for check in result.get("checks", []):
        print(f"  {'ok  ' if check['ok'] else 'FAIL'} {check['name']}: {check['detail']} ({check['seconds']}s)")
    print(f"self-test: exit {code}, {json.dumps({k: v for k, v in result.items() if k != 'checks'})}")
    return code == 0 and bool(result.get("ok"))


def ask(port: int, key: str, path: str, post: bool = False, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method="POST" if post else "GET",
        data=json.dumps(body or {}).encode() if post else None,
        headers={"X-Contatos-Key": key, "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def expect_voice_engine(env=None, *, find_spec=importlib.util.find_spec) -> bool:
    """Whether the built app must carry the bundled voice transcription runtime."""
    active_env = os.environ if env is None else env
    return active_env.get("SAUDADE_EXPECT_VOICE") == "1" or find_spec("faster_whisper") is not None


def voice_status_ok(voice_payload: dict | None, *, expect_voice: bool) -> bool:
    """With an empty isolated `HF_HOME`, a bundled engine must answer `why == 'no_model'`."""
    if not expect_voice:
        return True
    voice_eng = (voice_payload or {}).get("engine") or {}
    return voice_eng.get("why") == "no_model"


def plain_start(app: str, out: Path) -> bool:
    home = Path(tempfile.mkdtemp(prefix="saudade-first-"))
    env = {**os.environ, "SAUDADE_HOME": str(home), "HF_HOME": str(home / "hf")}
    for inherited in ("CONTACTS_ROOT", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        env.pop(inherited, None)
    expect_voice = expect_voice_engine()
    first = subprocess.Popen([app], env=env)
    try:
        state = home / "data" / "app.json"
        if not wait_for(state, 180, first):
            print(f"plain start: the app did not come up (exit {first.poll()})")
            return False
        port = json.loads(state.read_text(encoding="utf-8"))["port"]
        key = (home / "data" / "contacts.db.web.key").read_text(encoding="utf-8").strip()
        pong = ask(port, key, "/api/desktop/ping")
        print(f"plain start: port {port}, {pong}")
        time.sleep(10)   # the window and its first screen, alone
        screenshot(out / "first-run-alone.png")
        second = subprocess.run([app], env=env, timeout=120)
        print(f"plain start: a second start left with exit {second.returncode}")
        time.sleep(5)   # the window, brought forward
        screenshot(out / "first-run.png")
        meta = ask(port, key, "/api/meta")
        voice = ask(port, key, "/api/voice/status")
        voice_eng = voice.get("engine") or {}
        ask(port, key, "/api/desktop/quit", post=True)
        code = first.wait(timeout=60)
        print(f"plain start: closed with exit {code}; desktop = {meta.get('desktop')}; "
              f"setup = {meta.get('setup')}; voice = {voice_eng}")
        chosen = home / "data" / "config.json"   # what the first start took from the system
        print("plain start: first settings =", chosen.read_text(encoding="utf-8") if chosen.is_file() else "none")
        voice_ok = voice_status_ok(voice, expect_voice=expect_voice)
        if not voice_ok:
            print(f"plain start: expected bundled voice engine to answer 'no_model', got {voice_eng}")
        ok = (pong.get("app") == "saudade" and second.returncode == 0 and code == 0
              and (meta.get("desktop") or {}).get("mode") == "window" and not state.exists()
              and (meta.get("setup") or {}).get("first_run") is True and voice_ok)
        ok = data_step(app, env, home, out) and ok
        ok = start_over(app, env, home, out) and ok
        log = home / "logs" / "saudade.log"
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace")[-3000:])
        return ok
    finally:
        if first.poll() is None:
            first.kill()


def data_step(app: str, env: dict, home: Path, out: Path) -> bool:
    """The guide's second step (where each service's files are asked for and dragged in), in
    the real window: only its picture, for a person to look at."""
    process = subprocess.Popen([app], env={**env, "SAUDADE_START_AT": "#/welcome?step=2"})
    try:
        state = home / "data" / "app.json"
        if not wait_for(state, 180, process):
            print(f"data step: the app did not come up (exit {process.poll()})")
            return False
        port = json.loads(state.read_text(encoding="utf-8"))["port"]
        key = (home / "data" / "contacts.db.web.key").read_text(encoding="utf-8").strip()
        time.sleep(10)
        screenshot(out / "welcome-data.png")
        guide = ask(port, key, "/api/intake")
        ask(port, key, "/api/desktop/quit", post=True)
        code = process.wait(timeout=60)
        print(f"data step: {len(guide.get('sources') or [])} sources offered; closed with exit {code}")
        return code == 0 and len(guide.get("sources") or []) >= 5
    finally:
        if process.poll() is None:
            process.kill()


def start_over(app: str, env: dict, home: Path, out: Path) -> bool:
    """Erase everything and start over, as the Preferences screen asks for it."""
    process = subprocess.Popen([app], env=env)
    state = home / "data" / "app.json"
    key_file = home / "data" / "contacts.db.web.key"
    try:
        if not wait_for(state, 180, process):
            print(f"start over: the app did not come up (exit {process.poll()})")
            return False
        was = json.loads(state.read_text(encoding="utf-8"))
        key = key_file.read_text(encoding="utf-8").strip()
        for part in ("data", "sources"):
            (home / part / "kept-by-the-app.txt").write_text("x", encoding="utf-8")
        (home / "my-notes.txt").write_text("the person's own", encoding="utf-8")
        time.sleep(8)   # the window is up and has asked for its first screen
        where = ask(was["port"], key, "/api/desktop/data")
        shown = Path(where.get("folder", "")).resolve() == home.resolve()
        ask(was["port"], key, "/api/desktop/start-over", post=True, body={"confirm": "erase-everything"})
        code = process.wait(timeout=120)
        gone = not any((home / part / "kept-by-the-app.txt").exists() for part in ("data", "sources"))
        kept = (home / "my-notes.txt").is_file()
        print(f"start over: closed with exit {code}; folder shown = {shown}; the app's files gone = {gone}; "
              f"the person's file kept = {kept}; request left behind = {(home / 'start-over.json').exists()}")
        # The app opens again by itself, on the same folder, as on its first day.
        again, deadline = None, time.monotonic() + 180
        while time.monotonic() < deadline and again is None:
            try:
                now = json.loads(state.read_text(encoding="utf-8"))
                if now.get("pid") != was.get("pid") and key_file.is_file():
                    again = now
            except (OSError, ValueError):
                pass
            time.sleep(1)
        if again is None:
            print(f"start over: the app did not open again by itself; left in the folder: "
                  f"{sorted(p.name for p in home.iterdir())}")
            return False
        new_key = key_file.read_text(encoding="utf-8").strip()
        time.sleep(10)
        screenshot(out / "start-over.png")
        meta = ask(again["port"], new_key, "/api/meta")
        ask(again["port"], new_key, "/api/desktop/quit", post=True)
        closed = not wait_for_gone(state, 60)
        fresh = (meta.get("setup") or {}).get("first_run") is True and new_key != key
        print(f"start over: opened again on port {again['port']}; first run = {fresh}; closed = {closed}")
        return code == 0 and shown and gone and kept and fresh and closed
    finally:
        if process.poll() is None:
            process.kill()


def wait_for_gone(path: Path, seconds: float) -> bool:
    """True when `path` is still there after `seconds`."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not path.exists():
            return False
        time.sleep(0.5)
    return True


def main() -> int:
    app, out = sys.argv[1], Path(sys.argv[2]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    ok = self_test(app, out)
    ok = plain_start(app, out) and ok
    print("ALL GOOD" if ok else "SOMETHING FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
