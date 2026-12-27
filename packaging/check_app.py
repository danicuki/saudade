"""Checks a built app the way a user meets it. Run by the installers' build on each system:

    python packaging/check_app.py <the app's program> <folder for the results>

1. The self-test (`--smoke --window`): invented data through the whole fast chain inside the
   packaged program, then the native window opens on it. A picture of the screen is taken
   while the window is up (window.png).
2. A plain start on an empty folder: the app comes up, a second start finds it and leaves,
   a picture is taken (first-run.png), and the app closes when asked.

Exit code 0 only when all of it worked. Standard library only.
"""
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


def ask(port: int, key: str, path: str, post: bool = False) -> dict:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method="POST" if post else "GET", data=b"{}" if post else None,
        headers={"X-Contatos-Key": key, "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def plain_start(app: str, out: Path) -> bool:
    home = Path(tempfile.mkdtemp(prefix="saudade-first-"))
    env = {**os.environ, "SAUDADE_HOME": str(home)}
    env.pop("CONTACTS_ROOT", None)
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
        time.sleep(12)   # the window and its first screen, alone
        screenshot(out / "first-run-alone.png")
        second = subprocess.run([app], env=env, timeout=120)
        print(f"plain start: a second start left with exit {second.returncode}")
        time.sleep(8)   # the window and its first screen
        screenshot(out / "first-run.png")
        meta = ask(port, key, "/api/meta")
        ask(port, key, "/api/desktop/quit", post=True)
        code = first.wait(timeout=60)
        print(f"plain start: closed with exit {code}; desktop = {meta.get('desktop')}")
        log = home / "logs" / "saudade.log"
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace")[-3000:])
        return (pong.get("app") == "saudade" and second.returncode == 0 and code == 0
                and (meta.get("desktop") or {}).get("mode") == "window" and not state.exists())
    finally:
        if first.poll() is None:
            first.kill()


def main() -> int:
    app, out = sys.argv[1], Path(sys.argv[2]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    ok = self_test(app, out)
    ok = plain_start(app, out) and ok
    print("ALL GOOD" if ok else "SOMETHING FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
