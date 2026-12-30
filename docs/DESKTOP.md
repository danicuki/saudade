# The desktop app

Saudade for people who never open a terminal: an installer, an icon, a window. This page is for
whoever builds or changes it. Users read [INSTALL.md](INSTALL.md).

## What it is

The app is the same local web server and the same pages as `contacts web`, shown in a native
window instead of a browser tab. One process holds both:

- `contacts.desktop` chooses the user's data folder, starts the server on `127.0.0.1` in a
  thread, and opens the window with [pywebview](https://pywebview.flowrl.com/), which uses the
  web view each system already has (WKWebView on macOS, Edge WebView2 on Windows, WebKitGTK or
  Qt on Linux). No browser engine is shipped.
- [PyInstaller](https://pyinstaller.org/) packs Python, the libraries and the pages into
  `Saudade.app` / `Saudade.exe`. Nothing has to be installed first.

Why not a second interface in a native toolkit (Flutter, SwiftUI, WinUI)? Every screen would
have to be written and kept twice. The web view gives the user the same thing (an app with its
own window and icon) from the one interface that exists.

### The folder

`desktop.home_dir()` is the place each system reserves for an app's own data
(`~/Library/Application Support/Saudade`, `%LOCALAPPDATA%\Saudade`, `~/.local/share/saudade`),
or `$SAUDADE_HOME`. `desktop.prepare()` puts it in `CONTACTS_ROOT` **before** any module reads
`contacts.paths`: that is why `desktop.py` imports nothing else from the package at the top.
A `CONTACTS_ROOT` already in the environment (a developer's checkout) is kept.

### The first start

When the folder has no preferences file yet, `desktop.first_settings()` writes two: the
language (`language`, which the interface follows) and the country of phone numbers
(`default_region`), read from the computer's own settings (`desktop.system_locale()`:
`NSLocale` on macOS, the user's UI language and regional format on Windows, `LANG` elsewhere).
A language the screens are not written in falls back to English. After that only the
Preferences screen changes them. With an empty database the pages open on the welcome guide
(`meta.setup.first_run`).

### One instance, one port

The app tries the ports 47650–47659 in order (the terminal's `contacts web` keeps 8765). A
steady port keeps what the pages store in the web view between starts. It writes
`data/app.json` (`{"port", "pid"}`) while it runs. A second start reads that file, asks
`/api/desktop/ping` with the folder's key, and if the app answers, asks it to show its window
and leaves. On Windows the server takes its port exclusively (`SO_EXCLUSIVEADDRUSE`):
`SO_REUSEADDR` there would let two programs listen on the same port.

### What the pages may ask of the app

`contacts/web/desktop_api.py`, only while the app runs (`SHELL` set; `contacts web` answers 404,
so a page seen through a tunnel can never make the server's machine open a program):

| Route | What it does |
|---|---|
| `GET /api/desktop/ping` | "the app is here" (single instance; the browser mode's sign of life) |
| `POST /api/desktop/show`, `/quit` | bring the window forward; leave |
| `POST /api/desktop/open {url}` | open a link in the user's browser, mail program or messenger; only `http`, `https`, `mailto`, `tel`, `sms`, `whatsapp`, `sgnl`, `tg` |
| `POST /api/desktop/save {name, text}` | write a file the page built (a CSV) into Downloads, never over another |
| `POST /api/desktop/reveal` | show the data folder in the file manager |
| `GET /api/desktop/data` | where the data folder is and how much room it takes (the app's own folder only) |
| `POST /api/desktop/start-over {confirm}` | erase everything and start over: see below |

`/api/meta` carries `"desktop": {"mode": "window" | "browser", "own_data": bool}` (or `null`). With it, `app.js`
sends links that leave the app to `/api/desktop/open` and keeps "open in a new tab" in the one
window, and `lib.js` `saveFile()` saves through the server instead of a browser download.

The pages' Content-Security-Policy stays as strict as in the browser (`script-src 'self'`).
That rules out pywebview's `evaluate_js` (it uses `eval`): the app never pushes script into
the pages; the pages call the local server.

### Erase everything and start over

**Preferences** ends, in the app, with the card "Your data on this computer" (`views/own_data.js`):
the folder, its size, a button that opens it, and "Erase everything and start over". The person
types a word to confirm; the page then sends a fixed code to `/api/desktop/start-over`, which
refuses while a job runs.

nothing is erased while the app is open (on Windows a file in use cannot be removed, and a
half-erased folder under a running server helps nobody). The route leaves a note in the folder
(`start-over.json`) and tells the app to close. On its way out, with the server stopped and
the log let go, `desktop.erase` removes the parts the app keeps (`OWN_PARTS`: `data/`,
`sources/`, `demo/`, `webview/`, `logs/`; for the installed Mac app also what the system's web view
stores under the app's name in `~/Library/WebKit`, `Caches` and `HTTPStorages`, whose cache
holds the photos the pages showed) and then the note, and the installed app starts itself
again on the emptied folder, as on its first day. A part that could not be removed yet keeps the
note: the next start finishes the job before opening anything. A second start while the first
is still closing only brings that window forward.

### Demonstration mode

From the welcome guide ("Explore with sample data first") or **Preferences › Demonstration**
("Open with sample data" or "My data disguised"), the user can build a demonstration database
in `<home>/demo/` (via a child process writing to `<home>/demo.building/` and swapping at the
end) and switch into it without opening a terminal:

- `POST /api/demo/switch` records `switch.json` (`{"target": "demo" | "real"}`) through
  `desktop.ask_switch` and closes the window; on exit `desktop._open_again` relaunches the app
  with `--demo` (or without `--demo` when returning to real data), consuming `switch.json` on
  startup.
- In `--demo` mode, `paths.activate_root(<home>/demo, demo=True, real_root=<home>)` isolates
  databases, fresh preferences, search index, and `contacts.db.web.key` inside `<home>/demo/`,
  using a distinct `contatos_demo_<port>` cookie so switching back to real data never exposes
  or overwrites the real database key.
- When a disguised database is built, `POST /api/demo/reveal-shape` opens `<home>/demo/` in
  the system file manager so the user can inspect `shape.json`.
- "Erase everything and start over" removes `demo/` along with the rest of `OWN_PARTS`.

What is never erased: anything else in the folder (a file the person put there), what a link
inside the folder points to, and the original exports wherever the person downloaded them.
And the card is never offered on a working copy of the program (`desktop.OWN_HOME` is false
when the folder comes from `CONTACTS_ROOT` or holds `.git` / `pyproject.toml`): a developer's
`data/` and `sources/` are real archives.

### Closing

Closing the window ends the app. While a job runs (`JOBS.running()`), the window asks first
(`desktop._guard_close` flips pywebview's `confirm_close`) and the app asks the system to keep
the computer awake (`desktop.Awake`: an activity on macOS, which also keeps App Nap away; the
thread's execution state on Windows), because reading a large mailbox takes an hour. The
request ends with the job. There is no tray icon and nothing keeps running in the background:
see the backlog.

### Browser mode

`saudade --browser`, and the fallback when no web view can be opened (Windows without
WebView2, Linux without WebKitGTK or Qt): the pages open in the default browser and ping the
app once a minute; the app leaves five minutes after the last sign of life, unless a job is
running.

### The log

An installed app has no terminal, so `stdout` and `stderr` go to `logs/saudade.log` in the
data folder (2 MB, one older file kept). The program prints aggregate counts and error types
only (principle 3 of `CLAUDE.md`), so the log is safe to share.

## Building it

```bash
uv sync --group desktop
uv run pyinstaller packaging/saudade.spec --noconfirm    # dist/Saudade/, and dist/Saudade.app on macOS
```

PyInstaller does not cross-compile: each system's app is built on that system. The recipe
(`packaging/saudade.spec`) packs every non-Python file of the package (the pages, the English
catalogs), every `contacts` submodule (some are reached by name at run time), and, whenever
`faster-whisper` is installed in the build environment, the offline Whisper runtime
(`faster_whisper`, `ctranslate2`, `av`, `tokenizers`, `onnxruntime`, and
`silero_vad_v6.onnx`). It builds two programs from one analysis: `Saudade` (the window) and
`saudade-cli` (every `contacts` command, on the app's folder). Python runs in UTF-8 mode in
both.

| File | What it is |
|---|---|
| `packaging/launch.py`, `launch_cli.py` | the two entry points |
| `packaging/saudade.spec` | the PyInstaller recipe |
| `packaging/icons/` | the icon's drawing (`saudade.svg`), the pictures made from it, and `make.sh` that makes them |
| `packaging/macos/icns.sh`, `dmg.sh` | the macOS icon file and the disk image (run on a Mac) |
| `packaging/windows/saudade.iss` | the Windows setup program (Inno Setup 6), per user, no administrator rights; installs WebView2 when missing |
| `packaging/check_app.py` | starts a built app for real and checks it (below) |
| `packaging/RELEASE_NOTES.md` | the text of the GitHub release |

## Checking a build

`saudade --smoke` is a self-test that runs **inside the packaged program**, in a throwaway
folder, with invented data: the pages and the English catalog are served, SQLite has full-text
search, and a tiny mailbox and address book take the way of the welcome guide, by the same
requests the pages make (sent, recognized, put in place, then one job: extraction, the parallel
mail index with real worker processes, identification and the fast update chain). With
`--window` the native window opens and the pages start. Last, with the server closed, it
erases the folder the way "Erase everything and start over" does, which is where a file still
held open on one system would show. A file left out of the bundle or a library that behaves
differently on one system fails it.

`python packaging/check_app.py <program> <results folder>` runs that self-test with the
window and takes a picture of the screen; starts the app plainly on an empty folder (it must
come up on the welcome guide), starts it a second time (which must find the first and leave),
and asks it to close; then starts it once more at the guide's "your data" step, for a picture
of that screen in the real window. `SAUDADE_START_AT` (`#/…`, a screen of the app) is what
opens the window at a given screen.

`tests/test_desktop.py` covers the folder on each system, the single instance, the routes
above and their refusals, erasing the folder (what goes, what stays, a part still in use, a
working copy never touched), and runs the self-test (without a window) from a clean process.
`tests/test_own_data_browser.py` drives the Preferences card.

## Releasing

1. Set the version in `pyproject.toml` (`uv lock` afterwards) and merge to `main`.
2. `git tag v<version> && git push origin v<version>`.

`.github/workflows/release.yml` then builds on macOS (Apple silicon and Intel) and Windows,
runs `check_app.py` on each built app, makes the disk images and the setup program, installs
them on the build machine and runs the self-test from the installed copy, and publishes a
**pre-release** with the installers and `SHA256SUMS.txt`. The pictures and the self-test
reports of each system are kept as artifacts of the run (`results-*`). "Run workflow" on the
Actions page does everything except publishing.

`.github/workflows/tests.yml` runs the test suite on Linux, macOS and Windows at every push.

## Signing (not done yet)

The installers are not signed with a developer certificate, so each system asks the user once
(the steps are in INSTALL.md):

- **macOS** needs a Developer ID certificate from Apple (a paid yearly membership): sign with the hardened
  runtime (`codesign --options runtime --sign "Developer ID Application: …"`), then notarize
  the disk image (`xcrun notarytool submit … --wait`, `xcrun stapler staple`). With that,
  the app opens with one ordinary "downloaded from the internet" question. Today the app is
  signed ad hoc in `packaging/macos/dmg.sh`, which is what Apple silicon requires to run it
  at all.
- **Windows** needs a code-signing certificate (or a signing service) and `signtool sign` on
  `Saudade.exe`, `saudade-cli.exe` and the setup program. SmartScreen stops warning once the
  certificate has a reputation.

Both would be added to the build job of `release.yml`, with the certificates as repository
secrets.
