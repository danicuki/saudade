# Backlog

Current focus: **fewer clicks to operate** and **reviewing only what matters**. Next, overall
usability: operating from the web UI, seeing signal with less noise, and adding charts where a
single number misses the story. Clean before complete: remove clutter from a screen before
adding anything new.

Each workstream touches its own files and runs in its own git worktree (`CLAUDE.md`, "Working
in parallel"). When an item is finished, remove it from this file on the same branch. When two
workstreams share files, that dependency is noted below; they do not run at the same time.

## Screen principles (apply to every item)

Design tokens, typography, components, states, and the relationship-temperature scale live in
`docs/DESIGN.md`.

1. **No terminal commands in the web UI.** Wherever a screen used to say "run `contacts …`",
   show a button that runs the job locally with progress, or omit the hint.
2. **Resolved items disappear in place.** Once decided, removed, or marked, the row updates or
   leaves immediately, with **Undo** in the toast notice. Never reload the whole page, jump to
   the top, or reset active filters.
3. **Empty sections hide.** A card with no content is omitted, or reduced to a single quiet
   line.
4. **Numbers before prose.** Keep explanations to one short sentence; put details inside a
   collapsed "How it works" disclosure or a `title` tooltip.
5. **One primary action per screen**, visually emphasized; secondary actions stay quiet.
6. **Charts use `static/charts.js`**: hand-crafted SVG, no external libraries, and no CDN
   requests (nothing leaves the machine). Exact-number tooltips, existing dark-theme palette.
7. **Fits mobile width (390 px) with no horizontal scroll.**
8. **Verify with screenshots.** Before and after changing a screen, run
   `uv run --no-sync python tools/screens.py <dir> 1280` and again at `390` (isolated demo
   database; never reads `data/`). Inspect the PNGs before committing. Every new UI behavior
   gets a test in `tests/test_web_browser.py`.

## Languages: full English support (current priority)

Design and rules live in `docs/I18N.md`. Work runs in waves: a wave starts only after the
previous one merges into `main`, and workstreams within a wave touch disjoint files. Each
workstream ships a complete `locales/en/<area>.json` catalog and screenshots in `pt` and `en`
(1280 and 390 px).

### Leftovers from wave 2

- **Name lexicon cleanup (D3):** `COMPANY_NOISE` and `GENERIC_WORDS` (`roles_estimate.py`),
  `ORG_SUFFIXES` (`circles.py`), `memoria._CONNECT` (I7), and gendered given names in
  `relations.py` (`Andrea`, `Simone`, `Michele`, `Nicola` switch gender across languages);
  `"Filha"` and `"Neta"` count as surname particles in `relations.PARTICLES` rather than
  generational suffixes in `resolve`; `"s.a."` in `orgs.BUSINESS_WORDS` (`pt.py`) ends in a
  dot before `\b` and never matches. Missing forward/reply headers in pt/en:
  `"Begin forwarded message:"`, `"Início da mensagem encaminhada:"`,
  `"No dia ... escreveu:"` (pt-PT).

### Wave 4

- **D3, non-English app exports:** `sources.py`, `sources_facebook.py`, and HTML exports in
  `sources_instagram.py` (requires real format samples per language).
- **Complete `it` and `es` UI catalogs.**

## After languages

Stream B touches `home.js` and `app.js` and starts after the language waves. Stream L follows
wave 3.

### Stream B: Home and navigation (`home.js`, `app.js`, `web/data.py`)

1. **Single summary strip** replacing the 7 layer cards and 5 closeness cards: one stacked bar
   for layers (clicking opens **People** pre-filtered) plus 4 closeness counts, with details
   in tooltips.
2. **Compact action cards, max 5 rows each with "see all":**
   - Owed replies (`memoria.owed_replies`);
   - Cooling off (largest 12-month closeness drop);
   - Birthdays in the next 14 days.
3. **Your years in conversation:** monthly messages over the last 5 years stacked by channel,
   with a line for distinct people per month.
4. **Global quick search** (`Ctrl/Cmd+K` or `/`): jump to a person, company, circle, or
   screen with Enter.
5. **Shorter navigation menu:** combine Map, Circles, and Ties into one entry with three tabs,
   keeping current hash routes working.

### People stream (`people.py`, `resolve.py`)

- Product decision on stored contacts (no direct messages and no user annotation) across other
  screens: **People** now opens on `scope=known` by default, whereas **What's new** (`#/news`,
  newly imported address-book/social contacts), **Companies** (`#/companies/<uid>`, "Your people
  there"), **Lists** (`#/lists/<id>`, zero-closeness group/circle suggestions at the bottom),
  **Review > Auto-merged** (`#/review/merged`, zero-closeness name merges), and **Ask**
  (`people_query.find`) still include stored contacts by default.
- Adding phone numbers (and other non-email identities) by hand on a person's profile, reusing `owner_identities(kind, value, anchor, created_at)`.
- Language filter on **People** (`views/people.js`, `web/data.py`): show the count next to
  each language and add a "not identified" choice, so it is plain that people with no
  one-to-one text have no language.
- Language of the exchange (`languages.py`), the few people left without one: when the one or
  two days there are disagree, let the day that holds far more text decide (today: no
  answer); and count a lone typical word as a likely answer when it is of the language most
  people of the archive talk in (measure first: a lone word of another language is often
  wrong).
- Automatically undo merges that joined a person with a company service address.
- Completing communities (`people.py`, `resolve.py`): tune `CONTEXT_MIN_SHARED` and
  `CONTEXT_MIN_LIFT`; include `context` signals (including `context_name`) in
  `resolve_calib.py` features once enough user decisions exist in that slice; evaluate
  promoting unique full names across completing communities directly into `people.py`'s
  exact-name join without requiring global archive rarity; evaluate extending the same
  cross-check to organization domains and short nicknames.
- Tighten the "rare name" branch of `resolve.auto_ok`: on pairs the user reviewed, it is
  right about 85% of the time, even when the judge is very sure (relatives who share a rare
  full name). Let the calibration (`resolve_calib`) veto it, or send pairs where the
  calibration is low back to the queue, and measure how many merges that reopens first.
- **Two scans of the phones in signatures** (`people.py`, `identity.py`) and two almost equal
  `_person_signatures` (`gender.py`, `languages.py`): one of each is enough.
- **Mail texts corrected later** (`ingest.recut_bodies`, `accents.py`, `accents_ai.py`) leave no mark
  that the cache of phones in signatures sees, so a phone may stay unread until the next import.
- **Languages are worked out again once a day,** because the mark of their cache holds the day. The
  mail is no longer read for it, the chats are.
- **A batch of decisions on duplicates** (`actions.decide_matches`) is saved pair by pair; decide
  whether an interrupted batch should leave nothing (`resolve.decide(..., commit=False)`).
- **A place found online under the former id of a person who was joined to another** is not read
  (`places.py`), so it may disappear after the join. Reading it changes places already stored.

### Campaigns stream (`campaigns.py`, `web/campaigns_api.py`, `views/share.js`)

- A campaign can leave out the members of a chosen list (e.g. people already subscribed).
- **Write from Rewind.** A "write" link per person on **Rewind** (a reunion, someone missed,
  someone who usually writes around this date), going through the campaign rules: never for
  "do not contact", the blocked, or anyone the settings keep out of suggestions. Today the
  screen only links to the reconnect suggestions. Also touches `views/rewind.js`, so it does
  not run at the same time as the Rewind stream.

### Lists stream (`lists.py`, `web/lists_api.py`, `views/lists.js`)

- An imported address of someone who is not in the archive yet can become a new person from the
  queue of addresses without a person (today it can only be linked to someone or set aside).
- A long queue of addresses without a person: a text filter, and an option to show first the
  addresses with a strong candidate.
- Remove one imported address from a list (a typo in the file), without re-importing the list.

### Memory and Ask stream (`memoria.py`, `web/memoria_api.py`, `views/ask.js`)

The pilot of `docs/PERSONAL-MEMORY.md` (passages, word search, optional search by meaning, fixed
tools, a short answering loop, and an index that follows every update) and layers 1 and 2 of the
owner's `1 → 2 → 4 → 3` plan for deeper questions (`sheets.py`: dated person correspondence notes
and content-hashed year summaries grounded in passages, fed chronologically into wide-period and
relationship questions while citing only the underlying messages) are built. What remains for
Memory and Ask:

- **Research in depth (`research.py`): what is left.** The backed notes and year sheets are not
  among what it reads; a finished research is not kept after the page is closed; and a question
  plainly broad could offer the research before the quick answer.
- **Lists by subject (`subject_people.py`): what is left.** "Women who like wine" reads the subject
  and not the gender; the people a list finds cannot be kept as a list yet (**Lists** could start
  from it); and the backed notes of each person are not searched beside the messages.
- **Leftovers of the notes in Ask (`sheet_proof.py`, `sheets.py`).** A "not" in a line with several
  short clauses ("Oi, não vou, desculpa") can still prove the opposite, and "Meu visto foi negado"
  loses the note "did not get the visa"; "como conheci e como evoluiu", "os melhores momentos com"
  and "what happened between me and" are still read as questions about one fact; a person being read
  block by block may show a few facts twice until the reading ends; and codes written as
  "(em 2019, N1)" are left as they are.
- **Dated facts (`life_facts.py`): what is left.** Organizations with dates that LinkedIn, address
  cards and signatures give are not joined to the line of a life yet; the facts are not beside the
  messages when the model answers an open question; and a list cannot ask for them ("who lived in
  Lisbon in 2012").

- **Tell a sure answer from a likely one.** Most right answers carry the note "likely", because
  the local model rarely says it is sure, and its yes/no check of the cited messages tells right
  from wrong only in part. The owner's own right and wrong marks are the material to set it by.
- **Refresh a renamed person's passage headers on Profile.** Now that vector validity depends on
  passage body (`body_hash`) rather than headers or chat speaker prefixes, an inline rename on
  **Profile** (`owner_name`, which already clears `memoria._NAMES` immediately for structural and
  person-scoped queries) can also refresh that one person's passage headers in `memoria.db` on the
  spot without invalidating their vectors.
- **A name the owner gave, in a campaign's greeting.** Drafts greet people by `people.name`, so
  a private nickname given on **Profile** would appear in a message to that person. Let the
  campaign choose between the given name and the name the sources give, and show which one a
  draft uses.
- **Questions that name Instagram or ICQ.** A question that names one of them is not narrowed
  to that channel: the lexicon's `channel.words` and `memoria.CHANNEL_ORDER` do not know them.

### Messages stream (`web/messages_api.py`, `views/messages.js`)

- Split a Gmail thread (`gm_thrid`) in which the user wrote one-to-one messages separately to
  different recipients into one conversation per person, even when no person filter is active.
- Subject-only fallback grouping (`("sub", …)`) for email messages lacking `gm_thrid` can merge
  unrelated correspondents who happen to share a normalized subject.

### Data intake & onboarding stream (`intake.py`, `web/intake_api.py`, `views/welcome.js`)

- Read `ChatStorage.sqlite` directly from a local unencrypted iPhone backup (Finder / Apple
  Devices) by locating the file through `Manifest.db`, for people who use Windows with an iPhone.
- Choose from the UI which installed local models each step uses, with smaller profiles per
  computer (Apple Silicon Mac, Windows with and without a dedicated GPU); awaits owner decision.
- Read large archives in place without copying them into `data/` or `sources/` (via the desktop
  app's native file picker).
- Read Signal Desktop on the same computer from the desktop app, with one click, as it does
  with WhatsApp for Mac. Today Signal arrives from an Android backup only, or through the relay,
  which is set up in a terminal and sends to a second machine: a person with an iPhone has no
  way to bring Signal in. The relay already opens that database on macOS (key in the Keychain,
  `sqlcipher`); the app would need its own way to read it, with nothing to install by hand.
- "Explore with sample data" mode on first run before bringing in personal archives.
- Import `.mbox` archives from other mail clients (Thunderbird, Apple Mail).
- Take a folder dropped on the page as the export itself (LinkedIn, Facebook, Instagram,
  Twitter/X): a browser that unzips downloads leaves a folder, and today the guide asks for the
  `.zip` again (only Gmail's unzipped `.mbox` is taken as it is).
- Facebook HTML downloads in the newer markup: the Instagram reader takes a record written as
  a `<div>` (not a `<section>`), a date in a closing `_a6-o` line (no `<footer>`) and a
  labelled row of one cell (`sources_instagram._records`, `_labelled`, `_record_ts`). Meta
  writes both products with the same tool, so `sources_facebook` should take them too: move
  the three helpers there once a download in that markup is at hand to test with.
- An Instagram or Facebook HTML download without its time zone page has every date read as
  UTC (a few hours off): let the person say the zone on the Sources screen, as a setting.

### Demonstration stream (`demo_mode.py`, `demo.py`, `web/demo_api.py`, `views/demo_card.js`)

- The example base has no voice messages and no Instagram yet: add them when those streams
  land, in the showcase profile only (the default profile is the tests' fixed base).
- A server started with `contacts web --demo` shows **Back to my data**, but the browser has
  no key for that base: either hand the way back a one-time pass (as the desktop app does) or
  say on the button's screen where the address with the key is printed.
- "My data disguised" reads the source's names, addresses and sentences twice, once to build
  the filter that steers the invented values and once for the final check: read them once and
  feed both, to cut the wait on a large archive.
- When a draw of the disguised base fails its final check the job draws again, and the screen
  shows the same step for longer: say "drawing again" on the progress line.
- The final check of the disguised base takes capital and small letters for the same only in
  the Latin alphabet: a name in Greek or Cyrillic letters is found as it is written, not in
  another case. Fold the case of every alphabet (on both sides, byte length kept).

### Voice messages stream (`voice.py`, `voice_engine.py`, `voice_models.py`, `web/voice_api.py`, `views/voice_card.js`)

Step 1 (voice messages stored as `chat_messages.kind = 'voice'` with `chat_media`, content-addressed
audio files under `<sources>/voice/`, `GET /api/voice/<sha256>` with HTTP `Range`, inline player on
**Messages**, and per-source audio counts and hints on **Sources**), Step 2 on the server and
command line (`voice_engine.py` offline `faster-whisper` adapter, `voice.transcribe_pending`
newest-first incremental worker with per-model failure retry, `voice_transcripts.folded` SQL search,
voice transcripts in **Ask** passages, and `contacts voice` / `contacts voz`), and Step 3 on the
screen (`web/voice_api.py` codes-only background transcription and model-download routes,
`views/voice_card.js` on **Sources** and in the **Messages** voice filter, explicit-consent
anonymous Whisper model download into `~/.cache/huggingface/hub` with `outbound_log` audit and HTTP
`Range` resume, `voice_model` and `voice_auto` preferences, and PyInstaller bundling hooks in
`packaging/saudade.spec` + `packaging/check_app.py`) are built. Remaining steps:

- **Importing a Whisper model folder from disk on offline or firewalled machines.** People
  behind strict firewalls that block Hugging Face can already place a CTranslate2 Whisper folder
  in `~/.cache/huggingface/hub`, but the download panel on **Sources** has no button to pick a
  model folder already saved on a USB drive or local share.
- **Deleting audio files after transcription (opt-in preference).** Requires a durable
  `message → sha256` mapping table first, because source re-imports rebuild `chat_media` from the
  audio files currently present on disk.
- **Measure the engines before the big run.** On a sample: the speed and quality of each model
  size, the cost of the separate language pass (one more reading of the first seconds of every
  file, there so a short clip is never read as a language the owner does not speak), and a
  second engine that can use the graphics card of machines where this one cannot.
- **The audio reader is held at an older version** (`av<19` in the `voice` extra) because the
  engine passes it an argument the newer one refuses. Drop the limit when the engine catches up.
- **Keyword lists and languages reading voice transcripts.** Stories, roles, and topics read
  transcribed voice messages (`interactions.said_sql`); list suggestions by keyword (`lists.py`,
  `people_query.py`) and the languages of each person (`languages.py`) still read typed text only.
- **Audio files no message points to.** A file stays under `<sources>/voice/` after its message
  is gone (an archive re-imported without media, or an import that stops at the "incomplete
  download" check after storing some audio). Remove, at the end of an import that finished, the
  files whose `sha256` no `chat_media` row has, as the photo cache already does.
- **The phone's voice messages.** The relay brings the audio WhatsApp Desktop has, which is
  what that computer downloaded since it was linked; the years before are on the phone only.
  An iPhone backup on the Mac holds them (`Message/Media/…` of the WhatsApp shared group, found
  through `Manifest.db`), and that folder needs Full Disk Access, so the copy app is the one to
  read it: the backup's `ChatStorage.sqlite` and the audio of its voice messages, into a folder
  of its own in the relay (the import then reads it as one more copy). An encrypted backup
  cannot be read this way and has to be said. For Android, the audio is in the phone's
  `WhatsApp/Media/WhatsApp Voice Notes` folder.
- **The relay's audio is stored twice on the server** (in `sources/relay/…`, where the import
  finds it at every run, and in `<sources>/voice/` under its hash). A hard link when both are on
  one disk, or a record of what was already stored so the relay's copy can go, would halve it.
- **A voice message of Signal recorded on the computer itself** may be kept in a kind of audio
  the import does not take (the first bytes decide); count how many are left out on a real
  archive before adding a kind.
- **Audio files attached to emails.** Recognize voice notes and personal audio attachments in
  email `.mbox` archives separately from generic file attachments.

### Gender stream (`gender.py`, `people_query.py`, `views/people.js`, `views/person.js`)

Step 1 (embedded public first-name table, archive cues, `person_gender`, user overrides in
`owner_gender`, `estimate_gender` preference, **People** filter, and **Profile** line) is built.
Remaining steps:

- **Step 2, local model.** The first names still without an answer go to the local model, names
  only and in batches, as one more source (never above the table or the person's word).
- **Afterwards.** Drafts in languages with grammatical gender can agree with the person; Ask
  can count and filter by it; `relations.gender` can read the same table.

### Places stream (`places.py`, `web/places_api.py`, `views/places.js`)

Where the people of the archive are, and were over the years, on a map. Everything here runs on
this machine: no map tiles come from the internet (a tile server would learn which regions the
person looks at).

The place each source already says, the People filters, the profile line with its correction
and the Places map are built (`docs/ARCHITECTURE.md`). What remains:

- **Step 2: over the years.** `messages.tz_min` keeps the time zone each e-mail was written
  in: per person and year it says the band of the world they were in, and a change of three
  hours or more between years says they moved (it cannot tell two countries of the same band
  apart, and mail sent by a service comes in UTC and says nothing). The same reading from the
  hours a person writes at in the messengers (the quiet hours move with them). A year slider
  on the Places page.
- **An old declared place is still taken as today's.** A place read from a profile or a card
  counts the same whatever its age (only the ICQ cards are treated as old). With Step 2, a
  declared place seen many years ago should become "likely" and show its year.
- **Coordinates written as text.** Some profiles give a location as two numbers (latitude and
  longitude), with or without a label. The nearest city of the tables would resolve them.
- **The disguised demonstration does not mirror the map.** Its invented people get cities from
  a fixed list, so the share of people with a place and the spread by country are not those of
  the source. The shape could carry both as numbers per country code (a closed set), under the
  same checks as the rest.
- **Step 3, optional.** Some mail headers still carry the sender's own network address
  (`X-Originating-IP`, or the first `Received` hop when it is not the provider's server).
  Turning an address into a place needs a file of address ranges, downloaded once: opt-in and
  logged. The local model can also read "I moved to …" in the conversations, as one more piece
  of evidence.

### Live sync (second step)

- Keep the map up to date automatically after the first import: repeat the local Mac WhatsApp copy
  and Gmail reading on a configurable interval (off by default), showing "updated … ago" per
  source and running the fast steps incrementally. Known dependency: without a paid code-signing
  certificate for the app, macOS asks again for the WhatsApp permission on every launch (see
  "Signed installers").
- New mail after the first Takeout, for a person who never opens a terminal. Today it takes a
  new Takeout, or the relay's read-only login, which asks for an OAuth client file of the
  person's own and a terminal. Open question: which login a downloaded app can offer (the
  mail provider's read-only scope asks the app's publisher for a review; IMAP with an app
  password asks nothing of the publisher). Whatever the way: off by default, logged in
  `outbound_log`, and the password or token kept in the system's keychain, never in a file.

### Rewind stream (`rewind.py`, `interactions.py`, `web/rewind_api.py`, `views/rewind.js`)

- **A time zone of your own.** Days and years are cut at UTC when the stream is built; only
  "On this day" follows the device's time zone, shifted when it is asked. Add a generic
  setting (a time zone, default UTC) applied where `interactions.py` derives each row's day,
  so a late-evening message lands on the day its owner lived it. It changes the stream's
  fingerprint and every count by day or year (profile, Messages, Rewind), so it is one rebuild.
- **Weekday and hour rhythm** of a year (which days of the week, which hours), once days are
  local: at UTC the hours would be wrong for most people.
- **All-time records** ("your busiest year", "the longest streak ever", "the longest silence
  before a reunion"), computed once when the stream is built and stored, not on every page.
- **Small things left on the Rewind page.** The day grid's legend does not explain the hollow
  squares of days not yet lived in the current year. A card whose count is above zero but whose
  list is empty (arrivals that did not matter, people who may not be named) is not drawn at all.
  The strip has no Home and End keys. A one-year archive reads "from 2026 to 2026".
- **A moment beyond 64 bits.** `GET /api/messages/thread?around=<number>:0` answers 500, not
  400, when the number does not fit a database integer (`messages_api._parse_cursor`). The page
  no longer sends one; only a hand-typed request does. Touches `web/messages_api.py`.

### Stream L: lexicon consolidation (`lexicon/*.py`, `languages.py`, `campaigns.py`, `dossier.py`)

- Merge duplicate language-detection word lists (`detect.words`, `detect.short`, and
  `dossier.STOPWORDS`) into one, and move `NOTICE_STEMS`, `MEETING_STEMS`, `MACHINE_SUBJECT`
  (`languages.py`) plus `HEDGED_BY_LANG`, `FORBIDDEN_BY_LANG`, and extra `sensitive.*`
  patterns for `en`/`it`/`es` (`campaigns.py`) into `lexicon/*.py` under `output` scope.
- **ICQ in questions.** "Com quem eu falava no ICQ?" does not narrow to ICQ yet: `icq` is not
  in `people_query.MESSENGERS`, `MESSENGER_WORDS` or the `channel.words` lexicon. Adding it
  changes the `canal` enum the local model sees, so the Portuguese prompt changes too: re-run the
  question battery (`tests/test_ask_battery.py`) and keep the change to that enum only.

### Stream S: server and update pipeline (`web/server.py`, `pipeline.py`)

- **Steps only the command line starts.** `contacts accents --ai` (lost accents read in
  context by the local model), `contacts relations-model`, stories beyond the closest 300
  (`story --limit`) and `contacts relay` have no button. Each needs a place on a screen
  (**Sources** or **Preferences**), with the time estimate and the confirmation the other
  local-model steps already ask for.
- **What a failed update can do from a screen.** When the backup before an update fails, the
  command line can go on without it (`--no-backup`); a screen can only try again. And when a
  step in the middle of the whole chain fails, the command line resumes from that step
  (`--from N`), while the **Sources** screen runs the steps again one by one. Decide whether
  the screen offers either, and say so in the failure notice.
- **Ollama on another machine: connect to the address that was checked.** `ollama.check_private`
  resolves the name once per run and remembers the answer; the request then resolves the name
  again by itself. A name that later answers with a public address would be followed. Connect
  to the checked address (or check again on every connection) and cover it with a test.
- **Open web UI locking `contacts update`.** While `contacts web` was running after finishing
  a background profile job (and logging `"dossier falhou (OperationalError)"`),
  `contacts update --from 2` hit `"database is locked"` in `contacts people` (`kinds.apply`
  and a `DROP TABLE`) after the 300 s busy timeout, whereas stopping the web server let it
  pass. Audit long-lived connections (caches, `memoria`, worker threads) that might hold an
  open write transaction, and reproduce in a test.
- **The search index reads the base in one go.** `memoria.email_passages` and `chat_passages`
  keep one reading open for the whole rebuild, a minute or more on a big archive; meanwhile the
  write-ahead log of the base cannot shrink. Read a block of ids at a time.
- **Several questions to the local model at once.** Reading notes asks the model one block after
  the other. Ollama can answer a few at the same time (`OLLAMA_NUM_PARALLEL`), which needs more
  memory for the context of each. Measure on a free graphics card, with the same blocks, how much
  time two and three at once save, and only then suggest it on **Preferences**
  (`model_requests_at_once`, 1 by default).
- **Re-importing email rebuilds everything:** on a large archive the full chain takes many
  hours, spent mostly on role classification and the four passes of `people` (including
  rebuilding `interactions`, which takes seconds when nothing changed). Roles should reuse
  existing results for people whose underlying evidence did not change (stories now reuse
  content-addressed `story_notes` blocks across merges/rebuilds and skip routine daily messages).

### Desktop stream (`desktop.py`, `web/desktop_api.py`, `packaging/`, `.github/workflows/`)

- **Keep working with the window closed.** Today closing the window ends the app (it asks
  first while a job runs). A menu-bar / tray icon, "open at login", and scheduled updates would
  let a long import or the local-model steps go on in the background. On macOS the icon and the
  window both want the main thread: the window would move to a second process of the same
  program.
- **Choose the data folder on the first run** (another disk for a large mailbox), show how much
  space the folder uses, and move it later from **Preferences**. Today only `SAUDADE_HOME`.
- **A notice when a newer version exists.** It needs a request to the releases page: opt-in,
  logged in `outbound_log`, off by default.
- **Linux package** (AppImage or Flatpak). Today Linux runs from the source (`uv run saudade`).
- **Windows on ARM and one universal macOS app** instead of two disk images.
- **`contacts stats` on an empty folder** ends in a traceback (`no such table: messages`).

### Stream R: relay (`relay/mac_relay.py`, `relay_inbox.py`, source importers)

WhatsApp Desktop, Signal Desktop, and incremental Gmail already arrive via the macOS relay.
Remaining ideas:

- **Relays for Linux and Windows computers.** The sender runs only on macOS today. On Linux,
  Signal Desktop keeps its key in the Secret Service (libsecret/KWallet) or in plain config, and
  a scheduler would be a systemd user timer; on Windows, the key is protected by DPAPI and WhatsApp
  Desktop stores its data differently. Same output format, same rrsync write-only delivery.
- **Server side without systemd.** Let `contacts relay install` also set up a launchd agent, so
  a Mac can be the server too (today the inbox watcher needs Linux with systemd).
- **A time limit for an import that stands still.** The inbox watcher starts one import at a time;
  one that never ends blocks the next ones and keeps the base's write-ahead log from shrinking.
  Give the service a limit (`RuntimeMaxSec`, or a watchdog) and show on **Sources** that it was
  stopped.
- **Signal's backup is read twice** in one import (`import_signal`), and the audio files of
  WhatsApp, Telegram and Signal are read inside the write transaction: read them before it.
- **Newer ICQ clients.** `sources_icq.py` reads ICQ 99a–2003a (`.idx` + `.dat`). ICQ Lite and
  ICQ 5–8 kept history in other formats (`Messages.mdb`, `.qdb`, SQLite); read them the same
  way when someone has such a copy.

## Parked ideas (out of current focus — do not start)

- Campaigns: send once per couple; automatically detect who replied to a campaign.
- Introduction paths to distant contacts (`ties.path`).
- Expose draft sensitive-topic filtering as a preference.
- Clean up personal names attached to shared company identities (`orgs.py`).
- Extend calibration (`resolve_calib.py` style) to roles and person/company classification
  once enough user decisions exist.

## Waiting on product decision (do not start)

- **A damaged WhatsApp export beside good ones.** The good ones are imported and the damaged one
  is only counted in the log. Decide whether **Sources** should say which file to export again.
- **Reading LinkedIn and X from inside the app.** The importers already read what a tool of
  the person's own leaves beside the exports (`sources/linkedin/recentes/`: new connections,
  recent messages, the addresses a profile's contact window shows; `sources/twitter/recentes/`:
  the public profile of an account the archive knows only by number; and the photo folders),
  but the project ships no such tool: a new install has only what the official exports hold.
  Building it in would mean a second window of the app where the person logs in themselves, a
  slow reader with a daily limit that stops at the first login or verification request, every
  visit written to `outbound_log` first, off by default. What waits for a decision: both sites'
  terms forbid automated reading, so the risk of a restricted account is the person's and has
  to be said on the screen; a page that changes breaks the reader until the next version; and
  whether this belongs in the app, in a separate add-on that writes the same files, or stays a
  guided manual step (the app lists whom to look up, the person pastes what they find).

- **Several bases, or choosing the data folder on a screen.** The desktop app keeps one base
  per user of the computer, in the system's place for it; another folder is possible only
  through the `SAUDADE_HOME` environment variable. Two ideas wait for a decision: a screen
  that moves the data to another folder or disk (it needs a small note outside the data folder
  saying where the data went), and several bases side by side with a way to switch between
  them (one person keeping bases for different people). Until then, another user account of
  the computer is another base.

- **Sending a comment to the project.** The Comment button keeps a note on the computer and
  sends it to nobody; the person copies it from **Review** > **Quality** when they want to tell
  someone. A way to send a comment to the people who maintain the program would be a new
  outbound path: opt-in, logged beforehand, the text shown before it leaves, and an address that
  is a setting (the code names no project address). Waits for a decision.

- **Signed installers.** macOS needs a paid Developer ID certificate from Apple (sign with the hardened runtime
  and notarize); Windows needs a code-signing certificate or a signing service. Without them
  each system asks the user once before opening the app ([INSTALL.md](INSTALL.md) says what to
  click). Where the steps go in the build is described in [DESKTOP.md](DESKTOP.md). The
  maintainer decides whether and when to buy the certificates.

- **False friends in the address book.** When Italian or Spanish is enabled in archive
  languages, an address-book entry like `"Padre Marcos"` can be read as father of another
  Marcos (`"padre"` means father in it/es, priest in pt; same for `"Madre"`, `"Papa"`,
  `"Primo"`). `lexicon.mapping(..., strict=True)` is implemented and tested; wiring it into
  `relations._cards_naming` changes Portuguese behavior and awaits an explicit decision.
- **Measuring peak and today with the same formula.** Today's score sums all contact with a
  2-year half-life; peak counts only the busiest 2-year window. In a long relationship,
  today's score (and the "Over the years" curve) can rise above the peak (as noted on the
  card). Proposal: define peak as the highest historical "today" score (`closeness.py`). This
  rescales everyone and shifts who lands in "were close once".
- Company duplicate review queue ("same company?").
- Whether the "you wrote, no reply" layer should count only small personal emails or all sent
  mail.
- Using person-to-person relations (families, couples) on the circles map.
- Personal timeline (topics by year) and personal writing style (local LoRA trained on user
  articles).
- Placing drafts directly into an external mailbox (requires opt-in provider auth and outbound
  logging).
