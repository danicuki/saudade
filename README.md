# Saudade

*Saudade* (sow-DAH-jee) is the Portuguese word for missing someone.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/home-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/home-light.webp">
  <img alt="Saudade Home screen showing people to reconnect with and pending identity reviews on a synthetic demo archive" src="docs/media/home-light.webp">
</picture>

Saudade is a private, local-first personal relationship manager (PRM). It builds a map of the
people in your life from years of email, address-book contacts, Signal, WhatsApp, Telegram,
LinkedIn, Facebook, Instagram, and Twitter/X archives, and even the old ICQ: who you were close to, who you drifted away from,
and how to reach them today, so you can reconnect on purpose. Everything runs on your machine,
with local models; nothing leaves it unless you turn it on, provider by provider.

## A quick tour

[![Animated tour of Saudade walking through Home, a person's Profile, People filtered to Cooled off, Map, Circles, Ties, Ask, and Review](docs/media/tour.webp)](docs/media/tour.mp4)

*Click the tour to watch the full-resolution [MP4 video](docs/media/tour.mp4). Every name, address, and message shown here comes from the synthetic demo archive.*

<table>
  <tr>
    <td width="50%" valign="top">
      <img alt="People list with closeness meters, peak scores, roles, channels, and email status" src="docs/media/people.webp"><br>
      <sub><strong>People</strong> — Real people ranked by closeness today versus at their peak (with companies and mailing lists kept apart), so faded friendships surface immediately.</sub>
    </td>
    <td width="50%" valign="top">
      <img alt="Person profile showing relationship story, multi-year channel timeline, conversation rhythm, topics, and facts" src="docs/media/profile.webp"><br>
      <sub><strong>Profile</strong> — Years of email and chat stacked on one timeline alongside your relationship story, reply rhythm, topics, and sourced facts you can confirm or correct.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img alt="Concentric closeness map grouping contacts by relationship temperature and main role" src="docs/media/map.webp"><br>
      <sub><strong>Map</strong> — Concentric temperature bands place close contacts at the warm center and cooled-off ties further out, grouped by role and filterable by topic.</sub>
    </td>
    <td width="50%" valign="top">
      <img alt="Circle detail screen showing yearly activity, subcircles, and member list with copyable emails" src="docs/media/circles.webp"><br>
      <sub><strong>Circles</strong> — Social worlds assembled automatically from overlapping group chats, mailing lists, and domains, complete with yearly activity and subcircles.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img alt="Force-directed social graph highlighting one person's strongest ties and where you rank among them" src="docs/media/ties.webp"><br>
      <sub><strong>Ties</strong> — How the people in your archive connect to one another through shared groups and threads, showing where you stand among someone's strongest ties.</sub>
    </td>
    <td width="50%" valign="top">
      <img alt="Side-by-side duplicate review comparing LinkedIn and email identities for the same person" src="docs/media/review.webp"><br>
      <sub><strong>Review</strong> — Uncertain duplicate pairs compared side by side with shared groups and recent messages; your one-click decision survives every rebuild.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img alt="Outreach campaign with suggested recipients, reasons, and editable personal email drafts" src="docs/media/outreach.webp"><br>
      <sub><strong>Outreach</strong> — Share an article or reconnect one personal note at a time, with tailored drafts you review and open in your own mail client or messenger.</sub>
    </td>
    <td width="50%" valign="top">
      <img alt="Ask screen answering a natural-language question with an exact database count and exportable people table" src="docs/media/ask.webp"><br>
      <sub><strong>Ask</strong> — Ask plain-language questions of your archive; counts, dates, and filtered contact lists come straight from SQLite without leaving your machine.</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img alt="Mobile 390 px view of a person's profile showing closeness figures and best channel to reach them" src="docs/media/mobile.webp" width="280"><br>
      <sub><strong>Responsive down to 390 px</strong> — Full profile header, relationship temperature, and best channel to reach someone on a phone screen over an SSH tunnel.</sub>
    </td>
  </tr>
</table>

- Installing the desktop app (macOS and Windows): [docs/INSTALL.md](docs/INSTALL.md)
- How the system is built: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- How the desktop app and its installers are built: [docs/DESKTOP.md](docs/DESKTOP.md)
- What it does and how newsletter outreach works: [docs/PRODUCT.md](docs/PRODUCT.md)
- How to test, validate, and give feedback: [docs/VALIDATE.md](docs/VALIDATE.md)
- What happens to your data (also the privacy policy for your Google OAuth client): [docs/PRIVACY.md](docs/PRIVACY.md)

## Install

The simple way is the **desktop app**: download the installer for **macOS** or **Windows** from
the [Releases](../../releases) page. Saudade opens in a window of its own and walks you through
bringing your archives in, with no terminal. Step by step, including what each system asks the
first time you open it: [docs/INSTALL.md](docs/INSTALL.md).

The rest of this page describes the terminal way (`uv run contacts …`). It works on Linux, macOS
and Windows, and is what a home server or a developer uses.

**Want to look before bringing anything in — or present Saudade without showing anyone's
data?** The welcome screen and **Preferences › Demonstration** have a button that opens Saudade
on **sample data** (invented people, conversations, circles, and stories in a folder of their
own; from the terminal: `uv run contacts web --demo`). Once you have imported your own archive,
**Preferences › Demonstration** also offers **My data disguised**: an invented database built
strictly from the numerical shape (`demo/shape.json`) of your archive, with every name, address,
and text replaced by invented ones and checked by a byte-level scan ([docs/PRIVACY.md](docs/PRIVACY.md)).
A mark on every screen says which demonstration base is open, and one click returns to your own
data.

## Daily use

```bash
uv run contacts web       # open the local web UI; use the URL with the key printed in the terminal
uv run contacts update    # run the full pipeline in order (recomputes only what changed)
```

In the web interface:

- **Home**: how many real people are in your archive, split into layers that add up: people you
  had two-way conversations with, people you wrote to without a reply (and the reverse), people
  who appear only in shared groups or mailing lists, and people only in your saved contacts.
  Companies and mailing lists appear separately and are never counted as people.
- **What's new**: people who appeared since your last visit (or over 7, 30, or 90 days, via a
  first-ever conversation or a recent import) and conversations that moved, ranked by closeness
  with long-silence badges and group chats folded onto a single quiet row.
- **People** and **Map**: people only — who is close today, and who was once close and cooled
  off.
- **Messages**: read and search conversations across email and every messenger with
  accent-insensitive search, inline voice-message playback right from your local archive, and a
  **Voice** filter shortcut to transcribe pending voice notes into searchable text on screen
  (also available on **Sources**, with one-click Whisper model download showing size beforehand).
- **Places**: where your people are on an offline world map (no external map tiles or network
  calls), with countries shaded by count, city circles sized by area, closeness and role
  filters, counts of likely and unknown places, one-click drill-down into **People** by country
  or city, and manual place corrections on each **Profile**.
- **Rewind**: your life told in people, year by year — who you talked with on this date in
  earlier years, who usually writes around this time of year, who marked each era, and for any
  year its most present people, who arrived, who came back after a long silence, and who was
  missed. A row of a past day opens the conversation at that moment.
- **Companies**: banks, shops, services, and institutions, kept apart from people, showing
  message history and which of your people work there. If an entry is actually a person, click
  **It's a person** to return them to **People** across every future rebuild.
- **Circles**: the larger social worlds of your life (a community, university, company, school
  parents), assembled automatically from group chats, mailing lists, and organization domains
  that share the same people. Large worlds split into subcircles (a community's groups, a
  company's teams), and a person can belong to more than one. Names come from group titles via
  the local model (never from message bodies). You can rename or hide any circle, and your
  changes persist across rebuilds.
- **Profile** for each person: who they are, your shared history, and how to reach them today.
  Edit roles (`no` is also an answer), save personal notes, mark **Do not contact**, or **Split**
  identities that were merged by mistake. Work relationships distinguish three roles: **team**
  (worked for you), **colleague** (worked with you at the same company, project, or lab), and
  **business contact** (client, buyer, partner, investor, vendor).
- **Review**: pairs that might be the same person, weak automatic merges, uncertain roles,
  uncertain relations between people close to you, and the **Quality** tab (counts of your
  marks and decisions).
- **Relations between people**: on each **Profile**, mutual contacts show how they relate to
  that person ("likely spouse", "maybe colleague"), inferred from surnames, family groups,
  workplaces, shared landlines, and their roles toward you. One click confirms, `no` hides, and
  the menu picks another relation under **Family** (spouse, father, mother, son, daughter,
  brother, …, other relative) or **Other** (colleague, business, friends). "Y is father of X"
  displays as "father" on X's profile and as "son" or "daughter" on Y's. Every answer teaches
  the rules and survives rebuilds. Under "Who they are to you", mark exact kinship to you
  (mother-in-law, half-brother, ex-spouse, …) in one click. **Deduce kinship** derives logical
  consequences from what you marked (if someone is your mother-in-law and you marked your
  spouse, she is your spouse's mother) for one-click confirmation, and also runs automatically
  after each answer. `uv run contacts relations` recomputes (counts only); `--show` lists pairs
  with names.
- **Comment** (on every screen): note a bug, idea, or wrong datum. It stays on your machine and
  is sent to nobody; read, copy and erase your comments on **Review** > **Quality** (or with
  `uv run contacts feedback`).
- **Outreach**: paste an article or link (plus an optional version in another language); the
  system suggests who should receive it, why, and on which channel (email, WhatsApp, Signal,
  Telegram, LinkedIn; SMS only for close contacts with no other channel), drafts a personal
  note for each person, and lets you review, edit, and send. **Open in WhatsApp** opens the
  chat with the text pre-filled; for Signal and Telegram the text is copied to your clipboard.
  Outreach also suggests up to 3 active small group chats where you write regularly, provided
  the piece fits the members and nobody in the group is excluded from contact; members reached
  via a group have their pending individual cards skipped automatically. People who explicitly
  accept your newsletter can be exported as a CSV for Substack. Exclusions, channels, cooldowns,
  and group limits all follow your **Preferences**.
- **Preferences**: personal rules, each explained in plain language, that you toggle or tune:
  keeping former partners out of suggestions, treating blocked and muted accounts as "do not
  contact", campaign channels, retired apps, outreach cooldowns, Twitter/X bot detection,
  company keywords, closeness thresholds, archive/interface languages, and opt-in online
  lookups. Stored in `data/config.json`; after saving, the screen offers to run any step needed
  to update derived data.
- **Ask** (pilot): ask questions of your own archive ("when did I first exchange a message with
  X?", "who did I talk to the most in 2012?", "what did X tell me about Y?"). Counts and dates
  come straight from SQLite; open-ended questions are answered by the local model reading
  retrieved passages, citing every passage used (or stating nothing was found). On any profile,
  use **Ask about this person**. The keyword index is built with the first import and kept
  up to date by `uv run contacts update`; `uv run contacts memory index` rebuilds it by hand
  (add `--vectors` for semantic search on the GPU). Evaluate with
  `uv run contacts memory evaluate` (counts only).

### The `update` command

`uv run contacts update` creates a backup, imports sources, and rebuilds people, email status,
embeddings, topics, duplicate judgments, companies, circles, roles, person-to-person relations,
and stories, printing each step as `=== N/22`. Options:

| Option | Effect |
|---|---|
| `--no-import` | skip re-reading files in `sources/` |
| `--no-gpu` | run only fast rule-based steps, without the local model |
| `--no-backup` | skip the initial backup |
| `--from N` | resume from step `N`, skipping earlier steps |
| `--dns` | check email domain DNS (leaves the machine; requires `"dns": true` under `"online"` in `data/config.json`) |
| `--relations-model` | at the end, ask the local model about uncertain relations among close contacts |

If one source fails during import, its previous data is kept, the remaining steps run, and the
command exits with an error naming the failed source. If a later step fails, the pipeline stops
and prints the exact resume command (`uv run contacts update --no-import --no-backup --from N`).

Before starting GPU work, `contacts update` verifies that Ollama has every required model
installed; if any are missing, it exits immediately and prints the `ollama pull` commands.

If you switch embedding models, old topic vectors are cleared: run `uv run contacts embed` and
then `uv run contacts topics` (`contacts update` runs them in that order).

## Opening from another computer

The web server binds only to `127.0.0.1` on the machine running Saudade. To open it
from another computer, forward the port over SSH:

1. On the server: `uv run contacts web` (listens on port `8765`).
2. On the other computer, in a terminal:
   `ssh -N -L 8765:127.0.0.1:8765 <user>@<server>` — use the exact same port on both sides, or
   the server will reject the `Host` header (`"host not allowed"`).
3. In the browser on the other computer, open the full URL printed on the server terminal:
   `http://127.0.0.1:8765/?t=<key>`. The key lives in `data/contacts.db.web.key` and persists
   across restarts; delete that file to rotate the key.
4. If port `8765` is busy, change both sides together: `uv run contacts web --port 8766` and
   `ssh -N -L 8766:127.0.0.1:8766 <user>@<server>`.

The interface is intentionally not exposed on the local network.

## Bringing your data in from the screen

On a fresh database, opening Saudade in your browser launches the **Welcome** assistant
(`#/welcome`), and at any time later you can click **Add data** on **Sources** (`#/sources/add`):

1. Pick a platform to see step-by-step instructions and a direct link to its export page (you can
   mark long exports as *requested* and start right away with whatever you already have).
2. Drag the downloaded `.zip`, `.txt`, `.vcf`, `.json`, or `.sqlite` file straight onto the page
   (including per-conversation WhatsApp `.zip` or `.txt` exports from iPhone or Android, or copy
   directly from WhatsApp on the same Mac with one click inside the macOS desktop app). Saudade
   streams multi-gigabyte archives directly to local disk, verifies what is inside without
   trusting the file extension, and places it in the right folder automatically.
3. Enter your own email addresses (one per line, including older addresses and other domains that
   land in the same inbox) and click **Build my map** to run backup, Gmail extraction and
   indexing, owner address detection, source imports, people linking, and closeness circles in one
   local job with live progress. Afterwards, review any extra owner addresses found and check the
   optional local-AI card to see which Ollama models are already installed, download missing
   models with one click (no terminal required), or opt in to an Ollama running on another
   machine of yours over a private network.

## Adding new exports

Drop new export files into `sources/<platform>/` and run `uv run contacts update`.

| Source | Location |
|---|---|
| Gmail (Google Takeout) | Takeout `.zip` in the project root or `data/takeout/` → see Gmail steps below |
| Additional Gmail accounts | each account's Takeout `.zip` in `sources/gmail-<account>/` → see Gmail steps below |
| Address book (vCard) | `sources/contacts/*.vcf` |
| Signal (Android backup) | `sources/signal/`, with the recovery key in `sources/signal/key.txt` |
| WhatsApp (phone chat exports) | `sources/whatsapp/exports/` (`.zip` or `.txt` exported per conversation from iPhone or Android, without media) |
| WhatsApp (full SQLite database) | `sources/whatsapp/ChatStorage.sqlite` and `ContactsV2.sqlite` (from an unencrypted iPhone backup, or copied with one click from WhatsApp on the same Mac in the macOS desktop app) |
| WhatsApp Desktop, Signal Desktop & Gmail (incremental) | delivered automatically into `sources/relay/` by the relay → see "Two ways to run" below |
| Telegram (JSON export) | `sources/telegram/*.zip` |
| LinkedIn | `sources/linkedin/*.zip` |
| LinkedIn incremental | `sources/linkedin/recentes/connections.jsonl`, `messages.jsonl` and `contact_info.jsonl` (including optional `location`; see `docs/ARCHITECTURE.md`) |
| Facebook (HTML/JSON export) | `sources/facebook/*.zip` |
| Instagram (JSON/HTML export) | `sources/instagram/*.zip` |
| Twitter/X | `sources/twitter/*.zip` |
| Twitter/X public profiles | `sources/twitter/recentes/profiles.jsonl` (see `docs/ARCHITECTURE.md`): names the accounts the archive knows only by number |
| ICQ 99a–2003a | `sources/icq/`: the version folders from the old ICQ install (`2001a/`, `2002a/`, `2003a/`…, each with `<number>.idx` and `<number>.dat`), as folders or in a `.zip`. Every copy is read and each message counts once; a copy that is someone else's database adds only their conversation with you. |
| Photos by identity | `sources/fotos/<kind>/<name>.jpg` (`.jpg`, `.jpeg`, `.png`, or `.webp`; `<kind>` is `linkedin`, `twitter`, `instagram`, `email`, `phone`, … and `<name>` is the identity value with characters outside letters, digits, `_`, `.`, `-` replaced by `_`). Address-book photos are read directly from `.vcf` files, and WhatsApp profile photos arrive in `Profile/` from the relay (or alongside `ChatStorage.sqlite` in `sources/whatsapp/`). |

For address book, WhatsApp SQLite databases, and LinkedIn, replace the old export file with the
new one (for WhatsApp SQLite files, copy any `-wal` and `-shm` files at the exact same moment).
Per-conversation WhatsApp chat exports live alongside each other in `sources/whatsapp/exports/`
(re-exporting a chat with the same title via the assistant replaces its previous file, and
messages present in both a SQLite copy and an export are counted once). For other platforms,
older export zips can stay alongside newer ones.

Gmail uses its own rebuild sequence because email tables are re-indexed atomically from scratch
(additional Gmail accounts in `sources/gmail-<account>/`, one zip per folder, are ingested in
the same run and deduplicated across accounts):

```bash
uv run contacts backup       # back up beforehand
uv run contacts extract      # extract the mbox from the Takeout zip
uv run contacts ingest       # index the mbox into local SQLite
uv run contacts identify     # detect your own addresses and per-contact counts
uv run contacts me --review  # only if identify asks: confirm which addresses are yours (or use Preferences → You)
uv run contacts update       # run the rest of the pipeline in order
```

## Two ways to run: one computer, or your computer plus a server

- **Everything on one computer.** Saudade runs on the same computer that holds your archives.
  You feed it the exports described above (Takeout, backups, export zips) and run
  `uv run contacts update`. Nothing else is needed.
- **Your personal computer plus a server.** Your personal computer keeps the live logins to your
  platforms (WhatsApp Desktop, Signal Desktop). Saudade runs on another machine, such as a home
  server or a desktop with a GPU, holding only the data extracted from those apps. A small relay
  on your personal computer reads the apps' local data every few hours and sends the extracted
  data to the server. The server never gets your passwords, sessions, or encryption keys, so it
  cannot read or write anything on your accounts. The relay's own key can only write into one
  folder on the server (`sources/relay/`). It cannot read anything there or run commands.

### What the relay sends

From WhatsApp Desktop: its two SQLite databases (`ChatStorage.sqlite`, `ContactsV2.sqlite`) and the
profile photos (`Media/Profile`). From Signal Desktop: the relay decrypts the app's database
locally (with the key kept in the system keychain) and sends a minimal SQLite file with only
contacts, groups, and messages: no keys, sessions, or attachments. From Gmail (optional): if you
sign in on your Mac, the relay fetches only new messages with read-only access, strips attachment
bodies larger than 1 MB (keeping MIME headers so attachment counts stay right), and sends small
Takeout-style `.mbox` files: no Google client JSON, passwords, or tokens ever go to the server.
Everything travels over SSH with a dedicated key that `rrsync` restricts to write-only access
inside `sources/relay/`.

**The audio of voice messages** is not sent until you turn it on, on the Mac:

```bash
python3 relay/mac_relay.py voice on        # then: python3 relay/mac_relay.py whatsapp-app
python3 ~/.config/contacts-relay/mac_relay.py check   # how many there are and how big, nothing sent
```

From then on the audio files of the voice messages of both apps go too, and nothing else (no
pictures, videos or other files), so that the conversations keep what was said. WhatsApp's are
copied by Saudade Sync, which has to be built again for it (macOS asks for its permission
again, because the app changes); Signal's are decrypted on the Mac with the key Signal keeps for
each file, and checked. Each file goes once: the relay writes down what was delivered (numbers and
file names, no content) and deletes its own copies. `voice off` stops it; `voice again` sends
everything once more, for a server that started over.

Today the relay runs on **macOS** (it reads the apps where the Mac versions keep their data and
schedules itself with `launchd`), and the server side needs **Linux with systemd**. Relays for
Linux and Windows computers are welcome contributions (see [docs/BACKLOG.md](docs/BACKLOG.md)).

### 1. On the server (where Saudade runs)

```bash
uv run contacts relay install
```

This creates `sources/relay/`, installs and enables a user `systemd` watcher
(`contacts-relay.path` / `contacts-relay.service`) that automatically imports each delivery and
runs the fast update chain (`contacts update --no-gpu`), and prints the absolute path to
`sources/relay` (and `rrsync` path) to pass to the relay on your computer.

### 2. On your personal computer (macOS)

```bash
brew install sqlcipher rsync
git clone <REPO_URL>
cd <REPO_DIR>
python3 relay/mac_relay.py install --host USER@SERVER --dest /ABSOLUTE/PATH/ON/SERVER/sources/relay --lang en
python3 relay/mac_relay.py whatsapp-app
python3 ~/.config/contacts-relay/mac_relay.py run
```

Placeholders and options:

- `<REPO_URL>` and `<REPO_DIR>`: the Git URL of this repository and the directory created by
  `git clone`.
- `USER@SERVER`: the SSH login your computer already uses to connect to the server (used once during
  `install` to append the restricted `contacts-relay` key to `~/.ssh/authorized_keys` on the
  server).
- `--dest /ABSOLUTE/PATH/ON/SERVER/sources/relay`: the absolute path of the `sources/relay`
  folder on the server, printed by `uv run contacts relay install` (if `rrsync` on the server
  is not at `/usr/bin/rrsync`, also pass `--rrsync /path/on/server/to/rrsync` as printed).
- `--lang en`: prints relay messages in English (use `--lang pt` for Portuguese).

WhatsApp Desktop's files are protected by macOS, so one small app gets the permission to read them:

```bash
python3 relay/mac_relay.py whatsapp-app
```

It builds **Saudade Sync** in `~/Applications` (with Apple's command line tools, which
Homebrew already installs) and opens **System Settings > Privacy & Security > Full Disk Access**:
drag the app from Finder into that list and turn it on. The app
([`relay/whatsapp_copy.c`](relay/whatsapp_copy.c)) only copies WhatsApp's two databases and the
profile pictures into the relay's own folder (and, when you turned voice messages on before
building it, the audio files of the voice messages): it takes no arguments, does not use the
network and starts no other program. **Do not give Full Disk Access to Python**: any script on your computer
could then read your Mail, Messages, and other apps' data. If Python is already in that list,
remove it.

- *"python3.x" would like to access data from other apps* on every run means the app is not
  installed: **Allow** there lasts only until Python exits.
- The permission belongs to that exact app. Running the command again leaves it alone, unless a new
  version of Saudade changed it; then turn it on again.
- The copies of the conversations are deleted from your computer after each delivery.

On the first manual `run`, macOS also asks for **Keychain access** for Signal Desktop
(`"Signal Safe Storage"`): click **Always Allow** so scheduled background runs can read it
unattended.

After that, a `launchd` agent (`org.saudade.relay`) runs automatically every 4 hours
and at login, copying `~/.config/contacts-relay/mac_relay.py` so it keeps working even if you
move the cloned folder.

- **Check status:** run `uv run contacts relay status` on the server (delivery counts are also
  logged to `data/relay.log`), and inspect `~/Library/Logs/contacts-relay.log` on your computer
  (or run `python3 ~/.config/contacts-relay/mac_relay.py check` there to test local reading
  without sending).
- **Update the relay:** in `<REPO_DIR>` on your computer, run `git pull` and then
  `python3 relay/mac_relay.py update`: it puts the new file in place of the scheduled copy and
  reads and sends once.
- **Uninstall:** run `python3 ~/.config/contacts-relay/mac_relay.py uninstall` on your computer, and
  delete the line ending in `contacts-relay` from `~/.ssh/authorized_keys` on the server.

Older history imported from a Signal backup, an iPhone WhatsApp backup, or a Gmail Takeout archive
merges cleanly with relay deliveries; messages present in both copies are counted once.

### Gmail (Sign in with Google)

If you want new Gmail messages to arrive through the relay after your initial Takeout import, set
up a personal read-only OAuth client once on Google Cloud and sign in on your Mac:

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create a new project.
2. Go to **APIs & Services > Library**, search for **Gmail API**, and click **Enable**.
3. Go to **APIs & Services > OAuth consent screen**:
   - Choose **External** and fill in the required app name and your own email address.
   - Leave **Authorized domains** empty. If Google asks for a privacy policy and terms of
     service, use the GitHub links to this repository's `docs/PRIVACY.md` and `LICENSE` (or
     your own pages).
   - Add your Gmail address(es) under **Test users**.
   - Click **Publish app** to move it to **In production**. This step prevents Google from expiring
     your refresh token every 7 days. Because it is your own personal client, you do not need to
     submit it for Google verification; the "Google hasn't verified this app" warning screen during
     login is expected (click **Advanced > Go to ...** to continue).
4. Go to **APIs & Services > Credentials > Create Credentials > OAuth client ID**, choose
   **Desktop app**, and download the JSON file to your personal computer (never to the server).
5. On your Mac, sign in with that JSON file (pass the date of your last Takeout export in
   `--since`, or omit `--since` to start 30 days back):
   ```bash
   python3 relay/mac_relay.py gmail-login --client ~/Downloads/client_secret_....json --since YYYY-MM-DD
   ```
   A browser window opens for Google sign-in (`gmail.readonly` permission only). Your refresh
   token is stored in the macOS Keychain (`org.saudade.relay.gmail`), and the client JSON is copied
   to `~/.config/contacts-relay/google-client.json` (`0600`). To add more Gmail accounts, run
   `gmail-login` again for each account. To remove an account, run
   `python3 ~/.config/contacts-relay/mac_relay.py gmail-logout you@example.com`.

The server never gets your Google Cloud client credentials, OAuth access tokens, or refresh tokens:
it only receives the incremental `.mbox` files written into `sources/relay/gmail/`, appends new
messages to SQLite without re-indexing the whole archive, and keeps them if you later run a full
Takeout rebuild.

## First-time setup (new machine or fresh install)

1. Install [Ollama](https://ollama.com) listening on `127.0.0.1:11434` (the default; another
   machine of yours on a private network such as a home LAN or Tailscale can also be accepted on
   the welcome card or in **Preferences**) and pull the three models — either by clicking
   **Download this model** on the welcome card or from a terminal:
   ```bash
   ollama pull nomic-embed-text:latest
   ollama pull qwen3.8:latest
   ollama pull gemma4:26b-a4b-it-q8_0
   ```
   Optional, for **Ask** to also find what was said in other words (~0.6 GB):
   `ollama pull embeddinggemma:300m`.
2. Install Python dependencies with `uv sync` (add `--extra voice`, i.e. `uv sync --extra voice`,
   if you want local voice-message transcription from a source checkout). To transcribe voice
   notes, you do not need Ollama: open **Sources** (or the **Voice** filter in **Messages**),
   pick a Whisper model (`tiny` ~75 MB, `base` ~145 MB, `small` ~480 MB, or `large-v3-turbo`
   ~1.6 GB, saved in `~/.cache/huggingface/hub` after an explicit click), and run transcription
   offline on your CPU (it takes time on large archives and saves progress clip by clip, so you
   can stop and continue later; **Preferences › Voice** selects which installed model to use and
   lets you opt in to transcribing new arrivals on every update).
3. Create `data/config.json` with your primary email address (`"me"`); all other settings are
   optional and have sensible defaults (see the full table under "Configuration" in
   [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):
   ```json
   {"me": ["you@example.com"], "default_region": "US", "language": "en"}
   ```
   Then open **Preferences** in the web UI to review personal safeguards and rules: exclusions
   (former partners, blocked accounts, people who never replied), campaign channels, retired
   apps, outreach cooldowns, archive languages, and online lookups (all off until you turn them
   on).
4. For Gmail, place your Takeout `.zip` in the project folder (or `data/takeout/`) and run the
   Gmail sequence above (`extract`, `ingest`, `identify`, and `me --review` if prompted).
5. Place your other exports under `sources/<platform>/` (see table above), with any Signal
   backup key in `sources/signal/key.txt`.
6. Run `uv run contacts update`. The first full run takes hours while the local model processes
   your archive; later runs process only what changed.
7. Restrict file permissions so only your OS user can read your data:
   `chmod -R go-rwx data sources *takeout*.zip`

## Backups

`uv run contacts backup` writes mode-`0600` backups into `data/backups/`:

- `contacts-<date>.db`: a consistent online copy of the full SQLite database;
- `contacts-decisoes-<date>.json`: only the non-recomputable tables (same/different person
  decisions, roles and notes, "do not contact", your addresses, campaigns, newsletter consents,
  contact log, stable `uid`s, lists, and outbound request log), keyed by literal
  `(kind, value)` identities so they survive full re-ingestion.

The last 3 backups are kept (`--keep N` changes how many). `contacts update` runs a backup
automatically at startup; also run `uv run contacts backup` manually before `contacts ingest`.
Never delete `data/contacts.db`: your decisions live only there and in your backups.

## Privacy

- Nothing leaves your machine unless you explicitly turn it on, provider by provider, in
  **Preferences** > **Online lookups** (or in `data/config.json`:
  `"online": {"dns": true, "gravatar": true, "github": true, "website": true}`). Every outbound
  request is logged to `outbound_log` before it goes out.
- Personal safeguards are enabled by default: people you blocked or muted and former romantic
  partners are neither suggested in campaigns nor queried online unless you change those
  preferences.
- `data/config.json` is written with permissions `0600` (readable only by you).
- `contacts update` queries DNS only when you pass `--dns`. GitHub, Gravatar, and personal
  websites are queried only when you run
  `uv run contacts enrich --provider github|gravatar|website`; `uv run contacts enrich` alone
  shows which providers are enabled.
- All AI inference runs on your own Ollama: on this computer by default (`127.0.0.1:11434`), or
  on another machine of yours on a private network only after you explicitly accept it on screen
  (logged per step in `outbound_log`). Cloud models (`:cloud`) and public internet addresses are
  always refused in code.
- Voice-message transcription always runs offline on this computer (`HF_HUB_OFFLINE=1`).
  Downloading a Whisper model from the screen happens only after an explicit confirmation click
  showing the public Hugging Face repository and size beforehand, sends no token or personal
  data, and logs one `whisper_model` entry beforehand in `outbound_log`.
- Commands that display names or message content (`top`, `tags`, `profile`, `story --show`,
  `memory ask`, …) are for direct local use; all other commands print aggregate numbers only.
- `data/memoria.db` (the **Ask** search index) holds message text locally, stays out of
  backups, and can be rebuilt from scratch at any time with `uv run contacts memory index`.

## License

Saudade is free software under the [GNU Affero General Public License v3.0 or later](LICENSE).
You can use, study, and change it freely. If you distribute a modified version, or let others
use one over a network, you must share its source code under the same license.
