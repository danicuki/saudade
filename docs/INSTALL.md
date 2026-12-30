# Installing Saudade

Saudade is an app you install on your own computer. It opens in a window of its own, keeps
everything on that computer, and never needs a terminal.

- [macOS](#macos)
- [Windows](#windows)
- [The first time you open it](#the-first-time-you-open-it)
- [Where your data is kept](#where-your-data-is-kept)
- [Updating and removing](#updating-and-removing)
- [Local AI (optional)](#local-ai-optional)
- [If something goes wrong](#if-something-goes-wrong)
- [Linux, and running from the source code](#linux-and-running-from-the-source-code)

Download the installer for your computer from the project's **Releases** page:

| Your computer | File |
|---|---|
| Mac with Apple silicon (M1 or later; most Macs since late 2020) | `Saudade-<version>-macos-arm64.dmg` |
| Mac with an Intel processor | `Saudade-<version>-macos-x64.dmg` |
| Windows 10 or 11 | `Saudade-<version>-windows-x64-setup.exe` |

Not sure which Mac you have? Apple menu → **About This Mac**: "Chip: Apple M…" is Apple
silicon; "Processor: Intel…" is Intel.

> **These installers are a preview and are not signed with a paid developer certificate yet.**
> Because of that, macOS and Windows each ask once before opening the app. The steps below say
> exactly what to click. Nothing is wrong with your download; the systems show the same notice
> for any program whose author has not bought a certificate.

## macOS

1. Open the `.dmg` file you downloaded. A small window shows **Saudade** beside the
   **Applications** folder.
2. Drag **Saudade** onto **Applications**. Close the window and eject the "Saudade" disk in
   the Finder sidebar.
3. Open **Applications** and double-click **Saudade**. macOS says *"Saudade" Not Opened* (it
   cannot verify the app). Click **Done**.
4. Open **System Settings → Privacy & Security** and scroll down to the **Security** section.
   Beside *"Saudade" was blocked to protect your Mac*, click **Open Anyway**, then
   **Open Anyway** again, and confirm with your password or Touch ID.
5. Saudade opens. From now on it opens like any other app, from Applications, Launchpad or
   Spotlight.

On older versions of macOS (before 15), step 3 and 4 are shorter: right-click **Saudade** in
Applications, choose **Open**, and click **Open** in the notice.

If you are at ease with the Terminal, this one line does the same as steps 3 and 4:

```bash
xattr -dr com.apple.quarantine /Applications/Saudade.app
```

Saudade needs macOS 12 or later.

## Windows

1. Double-click `Saudade-<version>-windows-x64-setup.exe`.
2. If a blue window says **Windows protected your PC**, click **More info** and then
   **Run anyway**.
3. Follow the setup: it installs for your user only and does not ask for an administrator
   password. You can tick **Create a desktop shortcut**.
4. Saudade opens at the end of the setup. Later, find it in the **Start** menu.

Saudade's window uses a Microsoft component, **Edge WebView2**, that Windows 11 already has.
On a Windows 10 computer without it, the setup installs it from Microsoft: that is the one
moment the setup uses the internet.

## The first time you open it

Saudade opens in your computer's language when it is English or Portuguese (English
otherwise; the switch is at the bottom of the side bar), and takes the country for phone
numbers without a country code from the computer's region. Both can be changed in
**Preferences**. It starts empty and walks you through bringing your own archives in:

1. **Ask each service for a copy of your data.** The app shows, for each one (Gmail, your
   address book, WhatsApp, LinkedIn, Facebook, Instagram, Twitter/X, Telegram, Signal…), where to click and
   which options to pick. Some services send the file in minutes, others take a day or two.
   - **WhatsApp from your phone (iPhone and Android):** export conversations one at a time in
     WhatsApp (*Export chat → Without media*) and drag the `.zip` or `.txt` files straight in
     (bring your phone's address book too so chat names link to people).
   - **WhatsApp on this Mac (macOS app):** if you use WhatsApp for Mac on the same computer, click
     **Bring from WhatsApp on this Mac**. macOS will ask *"Saudade" would like to access data from
     other apps*: click **Allow**. If you clicked *Don't Allow*, quit Saudade, open it again, and
     try once more. (Never grant Full Disk Access.)
2. **Drag each file into the app** when it arrives. There is no need to unzip anything:
   Saudade reads the file as it comes and tells you what it recognized. (Safari unzips what it
   downloads; if you find a folder where you expected a `.zip`, the guide says what to drag.)
3. **Build your map.** Enter your own email addresses (one per line, including older addresses and
   other domains that forward into the same inbox) and click one button to read everything, find
   the people, and work out who you were close to. A large mailbox takes from twenty minutes to
   more than an hour; keep the window open (you can minimize it).

You can start with whatever you already have and add the rest later, from the **Sources**
screen.

Closing the window closes Saudade. If it is in the middle of a long job, it asks before
closing. While a job runs, Saudade keeps the computer from going to sleep on its own; on a
laptop, leave the lid open and the charger connected until it finishes.

## Where your data is kept

Everything Saudade knows lives in one folder of your user account. The app listens on
`127.0.0.1` only (this computer), and sends nothing anywhere unless you turn an online lookup
on in **Preferences**.

| System | The folder |
|---|---|
| macOS | `~/Library/Application Support/Saudade` |
| Windows | `%LOCALAPPDATA%\Saudade` (usually `C:\Users\<you>\AppData\Local\Saudade`) |
| Linux | `~/.local/share/saudade` |

Inside it: `data/` (the database, your decisions, daily safety copies), `sources/` (the export
files you dragged in) and `logs/` (a small log of the app).

- **Safety copy:** quit Saudade and copy the whole folder somewhere safe.
- **Another disk:** a mailbox of many years needs tens of gigabytes. To keep the folder on
  another disk, set the environment variable `SAUDADE_HOME` to the folder you want before
  starting the app.
- **See the folder:** **Preferences**, at the end: **Your data on this computer** shows where
  it is and how much room it takes, and **Open the folder** opens it.
- **Start over:** in the same place, **Erase everything and start over**. Saudade asks you to
  type a word, closes, erases what it keeps (the database, your decisions, the safety copies
  and the files you brought in) and opens again as on its first day. The original files you
  downloaded elsewhere are not touched. Doing it by hand works too: quit Saudade and delete
  the folder.

## Updating and removing

- **Update:** download the newer installer and install it over the old one. Your data folder
  is not touched.
- **Remove on macOS:** drag **Saudade** from Applications to the Trash.
- **Remove on Windows:** **Settings → Apps → Installed apps → Saudade → Uninstall**.

Removing the app never deletes your data: install it again and it carries on where it
stopped. To delete the data too, use **Erase everything and start over** before removing the
app, or remove the folder above.

## Local AI (optional)

Finding people, closeness, the map, circles, Rewind, messages and review all work without any
AI. Some extras (the written story of each relationship, roles, topics, **Ask**) use language
models running on your own [Ollama](https://ollama.com/download):

- **On this computer by default** (`127.0.0.1:11434`), so your messages never leave your machine.
- **On another machine of yours over a private network** (such as your home LAN or Tailscale),
  only after you explicitly accept it on the screen (or set **Ollama address** in
  **Preferences**). If your computer's `OLLAMA_HOST` environment variable points to another
  machine, Saudade shows an alert inside the card and waits for your choice before making any
  remote connection; once accepted, each AI step logs its destination beforehand in
  `outbound_log`.
  On a Mac, macOS may ask once whether Saudade may find devices on your local network; that
  question appears only after you accept the other machine, and the answer can be changed
  later in *System Settings → Privacy & Security → Local Network*.
- **Never in the cloud:** `:cloud` models and public internet addresses are always refused.

On a Mac with Apple silicon, local models use the computer's own unified memory; on Windows and
Linux without a dedicated graphics card, they run very slowly. On an ordinary laptop, leave this
part off; everything else works. At the end of the welcome guide, the local-AI card talks to
Ollama directly without going through system HTTP proxies, lists the models already installed,
and lets you download any missing required model with a single button click (no terminal
needed; `ollama pull` commands remain available under a collapsed *Prefer the terminal?*
section).

### Voice message transcription (optional)

Voice notes brought in from WhatsApp or Signal play right inside **Messages** without any model.
To turn spoken voice messages into searchable text on your computer, you do **not** need Ollama:

- Open **Sources** (or click the **Voice** filter in **Messages**) and pick a Whisper speech
  model to download straight from the screen: `tiny` (~75 MB), `base` (~145 MB), `small`
  (~480 MB), or `large-v3-turbo` (~1.6 GB). Saudade recommends a size for your computer's memory
  and processor cores and shows the public Hugging Face repository and size before anything is
  downloaded.
- Nothing of yours is sent. The request is anonymous, logged beforehand in `outbound_log`, and
  saved in the standard Hugging Face folder (`~/.cache/huggingface/hub`) so other local tools on
  your computer can share the same model without downloading it twice. You can cancel and resume
  an interrupted download.
- Once a model is on disk, transcription runs completely offline on your computer's processor
  (CPU). Because it runs on the processor, going through hours of voice notes takes time: each
  finished clip is saved right away, so you can click **Stop** (or close the app) and continue
  later from where it left off.
- In **Preferences → Voice**, you can choose which installed Whisper model to use and optionally
  turn on automatic transcription of new voice messages on every update (off by default).

## If something goes wrong

- **The app does not open, or the window stays blank.** Look at the log, `logs/saudade.log`
  inside the folder above. It holds counts and error names only, never names of people or
  message text, so it is safe to attach to a bug report.
- **macOS says the app "is damaged and can't be opened".** That is the same protection as in
  step 3 above, worded differently. Use the Terminal line in the macOS section.
- **Windows: nothing happens after the setup.** Open the Start menu and type "Saudade". If the
  window never appears, install
  [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) and try
  again.
- **You use the command line.** The same `contacts` commands of the README are in the app as
  `saudade-cli`: `/Applications/Saudade.app/Contents/MacOS/saudade-cli` on macOS,
  `%LOCALAPPDATA%\Programs\Saudade\saudade-cli.exe` on Windows. They work on the app's folder.

## Linux, and running from the source code

There is no Linux installer yet. From a checkout of the repository:

```bash
uv sync --group desktop --extra voice
uv run saudade              # a window, if the system has WebKitGTK or Qt; otherwise your browser
uv run saudade --browser    # always in your browser
```

Adding `--extra voice` installs the local `faster-whisper` speech engine so the app can
transcribe voice messages offline once you download a Whisper model on screen. `uv run saudade`
keeps its data in the folder of the table above, apart from a developer's `data/` in the
checkout. The README describes the terminal way (`uv run contacts …`), which still works on
every system.
