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

- **Re-slice message bodies when archive languages change:** `ingest.body_new_stale` and
  `recut_bodies` currently run only during `contacts identify`; wire them into **Apply
  changes** on Preferences (`updates_api.py`).
- **Reasons still formatted in Portuguese:** `role_estimates.reason` (`roles_estimate.py`) and
  relation reasons in `relations.py` (`reason_codes` are already stored; the UI still needs to
  render them).
- **Name lexicon cleanup (D3):** `COMPANY_NOISE` and `GENERIC_WORDS` (`roles_estimate.py`),
  `ORG_SUFFIXES` (`circles.py`), `memoria._CONNECT` (I7), and gendered given names in
  `relations.py` (`Andrea`, `Simone`, `Michele`, `Nicola` switch gender across languages);
  `"Filha"` and `"Neta"` count as surname particles in `relations.PARTICLES` rather than
  generational suffixes in `resolve`; `"s.a."` in `orgs.BUSINESS_WORDS` (`pt.py`) ends in a
  dot before `\b` and never matches. Missing forward/reply headers in pt/en:
  `"Begin forwarded message:"`, `"Início da mensagem encaminhada:"`,
  `"No dia ... escreveu:"` (pt-PT).

### Leftovers from wave 3

- **"In another language: rewrite" badge in the UI:** `story.story_of` and `status_for`
  already expose `lang`, `other_language`, and `notice`; `dossier.Dossier.story()` still needs
  to forward them and `person.js` needs to render the badge and rewrite button (calling
  `contacts story --lang <lang>` for that person). Same for topics and circles:
  `topics.other_language_count` and `circles.model_lang` exist, while `circles.js` and
  `map.js` still need the badge. Switching pt↔en currently re-requests every circle name
  because only one name is stored per circle; store one name per language, like topics.
- **CLI commands quoted in English UI strings:** `home.json` and `share.json` still mention
  `contacts atualizar` and `contacts memoria indexar`; update those English translations to
  `contacts update` and `contacts memory index`.
- **CLI option abbreviations:** `--lim` and `--mod` became ambiguous once bilingual option
  aliases (`--limit`/`--limite`, `--model`/`--modelo`) were added; require full flag names.
- **English story safety filter:** `"partner"` triggers the romance claim check on business
  phrases like `"your partner at the firm"`.

### Wave 4

- **T2, terminal output**, module by module (wrap remaining `print` and `SystemExit` strings
  in `t()`).
- **D3, non-English app exports:** `sources.py` and `sources_facebook.py` (requires real
  format samples per language).
- **Complete `it` and `es` UI catalogs.**
- **Final browser sweep:** a browser test walks every screen in English checking for
  Portuguese-only words.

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

- Adding phone numbers (and other non-email identities) by hand on a person's profile, reusing `owner_identities(kind, value, anchor, created_at)`.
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

### Campaigns stream (`campaigns.py`, `web/campaigns_api.py`, `views/share.js`)

- A campaign can leave out the members of a chosen list (e.g. people already subscribed).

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

- **Open web UI locking `contacts update`.** While `contacts web` was running after finishing
  a background profile job (and logging `"dossier falhou (OperationalError)"`),
  `contacts update --from 2` hit `"database is locked"` in `contacts people` (`kinds.apply`
  and a `DROP TABLE`) after the 300 s busy timeout, whereas stopping the web server let it
  pass. Audit long-lived connections (caches, `memoria`, worker threads) that might hold an
  open write transaction, and reproduce in a test.
- **Re-importing email rebuilds everything:** on a large archive the full chain takes many
  hours, spent mostly on role classification and the four passes of `people` (including
  rebuilding `interactions`, which takes seconds when nothing changed). Roles and stories
  should reuse existing results for people whose underlying evidence did not change.
- **FTS5 index for message text search (`messages_api.py`):** SQLite `LIKE` over ~600k chat
  messages and ~200k emails currently answers in ~0.34–0.38 s for ASCII terms and ~0.85 s for
  accented terms; an optional FTS5 table (with `unicode61 remove_diacritics 2` over
  `chat_messages.text` and personal `messages.subject`/`body_new`, rebuilt incrementally on
  import) would add diacritic-insensitive token/phrase matching in < 20 ms even on multi-million
  message archives.

### Stream R: relay (`relay/mac_relay.py`, `relay_inbox.py`, source importers)

WhatsApp Desktop, Signal Desktop, and incremental Gmail already arrive via the macOS relay.
Remaining ideas:

- **Relays for Linux and Windows computers.** The sender runs only on macOS today. On Linux,
  Signal Desktop keeps its key in the Secret Service (libsecret/KWallet) or in plain config, and
  a scheduler would be a systemd user timer; on Windows, the key is protected by DPAPI and WhatsApp
  Desktop stores its data differently. Same output format, same rrsync write-only delivery.
- **Server side without systemd.** Let `contacts relay install` also set up a launchd agent, so
  a Mac can be the server too (today the inbox watcher needs Linux with systemd).
- **What's new.** A screen (or **People** filter) showing people who appeared since the last
  delivery and conversations that moved, so new connections surface without searching.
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
