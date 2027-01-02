# Architecture

Saudade turns decades of communication into **unique people**, builds a **profile**
(dossier) for each one (who they are in the world and what their relationship with the user is),
and uses that understanding for **actions**: bringing what the user creates to the right people,
one personal message at a time.

## Principles

1. **Local and sovereign.** All data lives in local SQLite on this machine, and AI models run on
   the user's own Ollama: on this computer (`127.0.0.1:11434`) by default, or on another machine
   of theirs over a private network only after explicit acceptance on screen (`ollama_host`),
   while `:cloud` models and public internet addresses are always refused. Nothing leaves the
   machine without explicit permission *per provider*, and every outbound request is logged
   beforehand (`outbound_log`). The system never sends a message on its own: it prepares drafts,
   and the user approves and sends them.
2. **The user is the authority.** Every user correction (same person / different people, chosen
   display name, role, note, "do not contact") is stored separately, anchored to stable
   identities (email, phone, social profile), and survives every rebuild.
3. **Everything is recomputable except the user's word.** Sources → identities → people →
   understanding → actions. Each layer can be rebuilt from scratch from the layer before it;
   expensive local-model jobs store an input hash and only rerun when inputs change. User
   decisions and recorded actions are never recomputed: see "What is not recomputed" below
   (never delete `contacts.db`).
4. **Every fact carries provenance.** Each piece of profile information records where it came
   from (address book, LinkedIn, email signature, local model, user) and with what confidence.
5. **Right model for each job, measured.** Deterministic rules and counts where they suffice; a
   yes/no probability classifier for decisions; a generative model only for writing prose
   (stories, outreach drafts, short labels). Model changes are evaluated against user labels.
6. **Local privacy in tooling too.** CLI commands and logs print aggregate numbers by default;
   names and message content appear only in the local web interface and in explicit
   user-invoked `--show` commands.

## Layers

```
 sources/  ──►  1. SOURCES        per-platform importers → common schema
                 │                 identities · cards · chat_* · messages (email) · social_events
                 ▼
               2. IDENTITY        who is who
                 │                 link_decisions (user) · match_candidates (suggestions) ·
                 │                 people + person_identities + person_registry (stable uid)
                 ▼
               3. UNDERSTANDING   what we know about each person
                 │                 interactions · closeness · person_tags · person_topics ·
                 │                 person_story · email_status · person_org · circles → dossier (on demand)
                 ▼
               4. ACTION          outreach, reconnecting, invitations
                 │                 campaigns · campaign_people · campaign_groups · contact_log · do_not_contact
                 ▼
               5. INTERFACE       local web UI (127.0.0.1) + command line
```

### 1. Sources

One importer per platform (`sources.py` for address book / Signal / WhatsApp / LinkedIn /
Telegram, `sources_facebook.py`, `sources_instagram.py`, `sources_twitter.py`, `sources_icq.py`, and `ingest.py` for Gmail). Each
importer **deletes and rewrites only its own rows** (idempotent) into the shared tables:

Instagram (`sources_instagram.py`, `contacts instagram`) reads the official Meta download
(`sources/instagram/*.zip`) across three formats: current Meta Accounts Center JSON folders
(`your_instagram_activity/`, `connections/`, `personal_information/`), legacy 2018–2020
root-JSON files (`profile.json`, `messages.json`, `connections.json`), and HTML exports
(reusing `parse_html` from `sources_facebook.py`), repairing UTF-8-as-Latin-1 mojibake.
Numbered parts of the same download (within 7 days, ignoring browser duplicates) merge in one
run; if a partial re-export omits `messages/` or `connections/`, previously imported
conversations or social connections stay intact rather than being wiped, and every zip is
parsed in full before opening a single SQLite transaction. Direct and group chats (`inbox`,
`message_requests`, `archived_threads`, `secret_conversations`) drop reaction/bookkeeping
lines, record unsent messages (`deleted`) and calls (`call`, missed calls as `other`), and
identify the owner from the profile or, when absent, by cross-thread recurrence. Because
current JSON/HTML DMs list display names while legacy DMs and connection lists carry
`@username`, a DM participant links to `("instagram", username)` only when their name or a
1-to-1 thread folder slug safely names that `@username`, and otherwise gets
`("instagram", "name:" + key)` with the display name on its card so `people.py` joins by rare
name without guessing handles. Followers, following, close friends, follow requests, and
blocked accounts populate `social_events` (weak signals such as likes, comments, unfollows,
and restrictions attach only to accounts already known from chats or connections so viral posts
never create strangers), and uploaded contacts (`synced_contacts`) create phone/email cards.
`tools/measure_instagram.py` inspects any archive zip read-only and prints aggregate counts
and unknown schema keys only; a key name is printed only when it reads like a label, comes
back in more than one entry, and has few neighbours, so a value used as a key is counted and
never shown. A download that holds photos, videos and voice clips but none of the files read
here (Meta splits large downloads into several zips, and a request can leave messages and
follower lists out) is told apart by its folders (`media_only_summary`): the upload screen
refuses it with the reason `instagram_media_only` and its counts, says to send the other zip
or to request again, and does not keep the file; beside the data part it is read without
changing anything.

ICQ (`sources_icq.py`) reads the databases of the classic client, ICQ 99a to 2003a: each
`<number>.idx` + `<number>.dat` pair under `sources/icq/`, as folders or inside zips. The
`.dat` is paged (a 205-byte header every 64,000 bytes of 64-byte slots), so an entry that runs
past the end of a page continues after the next header. Messages keep the UTF-8 copy when
there is one, else the text in the Windows code page named by their rich-text copy. A message
seen in several copies counts once. Contacts and chats come only from the owner's own
databases: those whose "My Details" carry one of the owner's addresses (or a number the owner
claimed with "Isto sou eu"), else the account most copies belong to. A database renamed to
the owner's number gives itself away by talking to that number. From someone else's database
only their conversation with the owner is kept, turned around, and only the messages the
owner's copies lack. When the owner's number was put on that database, its real owner is the
one person the matching messages in the owner's copies are with. A run of three or fewer
messages more than a year from the rest of its database is damage and is dropped. A contact's
card takes the fullest name: the first and last name the person wrote, else the name the owner
gave them on the list (`MyDefinedHandle`) when it has two words or more; the owner's name for
them goes in the nickname when it says something else. Their company and every address they
listed (`PrimaryEmail`, `MoreEmails`, from every copy) come in too, so an address also seen in
the mailbox joins them to that person.

LinkedIn reads the official export (`sources/linkedin/*.zip`) and, alongside it, optional
incremental files placed in `sources/linkedin/recentes/`: `connections.jsonl` (`slug`, `name`,
`position`, and `connected_on` formatted like the export) and `messages.jsonl` (latest message
per recent thread: `conversation` matching the export's conversation ID, `members`, `from` slug
or null for the user, `from_me`, `at` in ms, `text`). Data already present in the export keeps
the export's version; messages appearing in both (same thread, direction, and timestamp ±1 s)
are counted once. A third file, `contact_info.jsonl` (`slug`, optional `emails`, optional
`location`), holds what a profile shows in its contact window and header: addresses join that
connection like the export's "Email Address" column (except desk and machine addresses), and
`location` feeds `places.py` (including lines carrying only `slug` and `location` without
`emails`), only for a profile already known. Any external collector producing those files lives
outside this repository.

The Twitter/X archive names only the accounts mentioned in the owner's tweets: someone met in
direct messages alone is a bare account number. What their public profiles say can be placed in
`sources/twitter/recentes/profiles.jsonl`, one object per line: `id` (the account number),
`handle`, `name`, `bio`, `location`, `website` (host and path as shown), `category`, and `on`
(ISO date of the reading; the last line of an account wins). It completes the card of an account
the owner dealt with (the display name only when the archive has none, without emoji and
taglines) and fills `twitter_profiles`; it never creates a person. Photos go in
`sources/fotos/twitter/<id>.jpg`. The collector of this file also lives outside the repository.

Matching reads these profiles, and the @ of every account, as evidence: an @ equal to the start
of one other person's email address or to their LinkedIn address, a profile whose site is their
email domain, a contact written in the bio, and an X or LinkedIn link someone signs their own
emails with. An @ that is the name of the other side's domain is the company's account and links
nobody.

WhatsApp and Signal each merge local copies cleanly when present: a phone database
(`sources/whatsapp/`, or Signal backup in `sources/signal/`), what the relay on a second
computer sends (`sources/relay/`, `relay/mac_relay.py`), and — for WhatsApp — per-conversation
chat exports (`sources/whatsapp/exports/`, parsed by `whatsapp_export.py` from iPhone and Android
`.zip` or `.txt` files across `pt`/`en`/`es`/`it`, resolving DD/MM vs. MM/DD across the whole
file, multiline bodies, system notices, voice notes vs. generic media, and sticker/deleted markers). Inside the macOS
desktop app, `GET /api/intake/whatsapp-local` counts local voice files and total audio bytes in
`Message/` before copying, and `POST /api/intake/whatsapp-local` copies `ChatStorage.sqlite`,
`ContactsV2.sqlite`, `Media/Profile` (`sources/whatsapp/Profile/`), and — only when the request
says `include_voice: true` — the audio files referenced by `ZWAMESSAGE.ZMESSAGETYPE = 3` strictly
inside `Message/` (`sources/whatsapp/Message/`), leaving photos and videos untouched, straight from WhatsApp for
Mac using SQLite's online backup API while macOS prompts for cross-app data access. The screen
touches the WhatsApp folder only after the person clicks **Trazer do WhatsApp deste Mac** (so the
macOS prompt never appears just because a card opened): it counts first, shows how many voice
messages there are and their size, and copies audio only when the person then chooses to.

**Voice messages** (`voice.py`, `voice_engine.py`, `contacts voice`) are stored as first-class
`chat_messages` rows with `kind = 'voice'` (counted identically to `media` by `kinds.known_where`,
`people_query`, and `memoria.owed_replies`; in `interactions` and `closeness`, untranscribed voice
messages weigh like `media`, whereas non-empty transcriptions in `voice_transcripts` count by their
spoken character length under the per-message cap) alongside a recomputable metadata row in
`chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)`. When a source archive carries
the readable audio file — WhatsApp `ChatStorage.sqlite` (`ZMESSAGETYPE = 3`, `ZMOVIEDURATION`,
`ZMEDIALOCALPATH` jailed inside `Message/`) and exported `.zip` chats (`PTT-*`, `AUD-*`,
`*-AUDIO-*`), Telegram (`media_type == "voice_message"`, `duration_seconds`, `file`; round
`video_message` stays `media`), Instagram and Facebook (`audio_files` in JSON and `<audio src>`
in HTML) — `voice.store` writes it content-addressed under
`<sources>/voice/<sha256[:2]>/<sha256>.<ext>` (mode `0600`, closed extension set
`opus ogg oga m4a mp4 aac mp3 amr wav caf`, 50 MB per-file cap; erased with `<sources>/` on
**Start over**). An audio file that cannot be read (damaged, protected by a password, too big)
costs that one audio, never the import: the message stays a voice message without a file
(`voice.try_store_member`). A Signal Android backup brings no audio file: it says which
messages are voice messages (`VOICE_MESSAGE`) and how long they are, and so does the Mac relay
(from the message row in older Signal Desktop versions and from the `message_attachments` table
in recent ones: only how many attachments a message has, the voice mark and, when the app wrote
it, the length; no path, name or key). The relay sends audio only after the owner turns it on
there (`mac_relay.py voice on`), and then only the audio of voice messages. WhatsApp Desktop's
files are copied by the copy app built for it (`-DSAUDADE_VOICE`: the choice is compiled in, so
nothing else on that computer can turn it on), by the paths the database gives, one folder at a
time and never through a link, into `whatsapp/Message/`, where the import already looks.
Signal Desktop's are decrypted on the Mac (16-byte IV, AES-256-CBC, HMAC-SHA256, with the
64-byte key the app keeps per file), cut to their real size, checked against the hash Signal
wrote down and by their first bytes, and sent as `signal/attachments/<sha256>.<kind>`, named
in the small file's `voice_path` column. A file goes once: the Mac keeps a list of what was
delivered (media row, size and date for WhatsApp; file names for Signal) and deletes its
copies after each delivery, and the copies in `sources/relay/` stay as the import's source. Duplicate copies of the same voice message merge duration and `sha256` without
duplicating the message or the blob; an Android WhatsApp export without media writes the same
"media omitted" line for a photo and for a voice message, so such a line is taken as the same
message as a voice message another copy knows at that minute. Transcriptions live separately in durable
`voice_transcripts(sha256 PRIMARY KEY, text, folded, language, engine, model, seconds, created_ts)`
(migrating older tables in place and backfilling `folded = text_index.fold_text(text)` once),
keyed by content hash so re-importing sources never discards a transcription. Local transcription
(`voice_engine.py`, `voice.transcribe_pending`, `contacts voice --transcribe`; the engine is the
optional `voice` extra, `uv sync --extra voice`, and without it the command says the engine is
missing) lazily loads an
offline `faster-whisper` model (`HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, both forced,
`local_files_only=True` everywhere, refusing `:cloud` tags and never downloading models; default
on-disk search order `large-v3-turbo → large-v3 → medium → small → base → tiny`, half of logical
CPU threads), reuses the loaded model across files, picks the highest-probability language among
the owner's archive languages (`data_languages` in the owner's order, then the language of the
screens, which never goes first; with nothing heard to tell them apart the model decides) before
decoding speech
with `vad_filter=True` and `condition_on_previous_text=False`, and drops segments flagged as
non-speech (`no_speech_prob ≥ 0.6` with `avg_logprob ≤ -0.8`). Pending files are processed
newest-first (`voice.pending(..., retry=(engine, model), newest_first=True)`), committing each
file so `Ctrl+C` or `should_stop()` preserves completed work; damaged or failing files record
`text = NULL` with the `(engine, model)` tried so subsequent runs skip them until the engine or
model changes, or `--retry-failed` asks for them again. A broken engine must not mark the whole
archive as failed: after `voice.FAIL_STREAK` failures in a row the engine is given a sound file
that is certainly good, and if it fails that too the run stops (`"why": "engine_failing"`) and
those files go back to the queue. A search over transcripts never changes the base (rows not
folded yet are folded on the fly). `contacts voice` prints aggregate counts only and calls `memoria.refresh()` after
saving new speech transcripts. From the screen (`web/voice_api.py`, `views/voice_card.js` on
**Sources** and in the **Messages** voice filter), `GET /api/voice/status`,
`POST /api/voice/transcribe`, and `POST /api/voice/stop` drive the same incremental worker as a
single `server.JOBS` background job (returning strictly codes, booleans, and numbers, calling
`memoria.refresh` when new speech was transcribed, and stopping cooperatively via `should_stop`
so finished clips stay committed). Missing Whisper models (`tiny`, `base`, `small`,
`large-v3-turbo`, recommended by local RAM and CPU core count) can be downloaded on screen via
`POST /api/voice/models/download` and `POST /api/voice/models/cancel` (`voice_models.py`):
only after an explicit `accept: true` click (refused in demo mode), logged beforehand in
`outbound_log` (`provider = "whisper_model"`, `person_uid = NULL`), fetched anonymously
(`token=False`, `HF_HUB_DISABLE_TELEMETRY=1`, fixed Hugging Face repository URLs in code) with
HTTP `Range` resumption (`blobs/<oid>.incomplete`, SHA-256 verification, and `refs/main` written
last so partial downloads are never seen as installed) directly into the standard Hugging Face
cache (`~/.cache/huggingface/hub` or `HF_HOME`), while `voice_engine.py` remains strictly
`HF_HUB_OFFLINE=1`. When `voice_auto` is enabled in `settings.py`, `voice.auto_transcribe()`
runs best-effort before `memoria.refresh` at the end of `contacts update`, `POST /api/sources/run`,
`POST /api/preferences/apply`, and `POST /api/intake/build`, never failing the update if the
engine or model is absent or errors. In exported
WhatsApp chats, the owner's sender name comes from `settings.get("whatsapp_my_names")`, else the
single sender present in every received export (when 2 or more exist), else the non-title sender
of a two-person chat (otherwise the UI asks `whatsapp_who_is_me` without guessing); each other
sender resolves in order to an E.164 `phone` when the name is a phone number, a `ContactsV2.sqlite`
phone identity when the normalized name uniquely matches one contact in `book`, or
`("whatsapp", "name:" + key)` (`~ Nickname` stores the pushname in `nickname` with an empty
`name`). Conversations merge into one (groups by WhatsApp JID or unique normalized group title, or
Signal group master-key hash; direct chats by person), and messages present in multiple copies
count once (WhatsApp SQLite copies by `ZSTANZAID` or text within 2 s; WhatsApp chat exports by
conversation, side, `kind`, and text within 90 s because Android drops seconds; Signal by
conversation, second, direction, and sender), deduplicating only across copies while preserving
repeated identical messages within the same copy. If the Signal Android backup key is absent,
previously imported rows stay and Signal Desktop adds newer history; a row without text already
here is corrected in place when the new copy names it better (an "other item" that is a photo
or a voice message, a voice message whose length is now known). Signal Desktop arrives in a
minimal normalized SQLite format (`contacts`, `groups`, `messages`, `meta.format`) — never the raw
encrypted database or account keys.

What was said is also read as text: `interactions.said_sql` gives a chat message's typed text plus the
transcription of its voice message, and `classify.snippets` (roles, evidence, stories), the story reader's
blocks, the topic units (`embed`, `topics`), and the group sample of a story all use it. Model prompts see it
after `[áudio transcrito]` (`markers.TRANSCRIBED`); topic vectors leave that mark out. A person without
transcriptions gets exactly the same text as before, so nothing kept by hash is computed again for them.

**Lost accents** (`accents.py`, `contacts accents`): Google Takeout writes 8-bit Latin-1 mail with
each accented letter already replaced by U+FFFD, so the letter is not in the file. After `ingest`
and `import`, the words of intact mail and chats fill in each lost letter when one word clearly
fits (alone, or by its neighbours); otherwise the mark stays. It changes `messages` and the names
in `message_addresses`, never the source files, and `ingest` redoes it from them.
`contacts accents --ai` (`accents_ai.py`) asks the local story reader model about the marks left,
showing it the whole line. An answer counts only when it is the same word with nothing but the
marks filled. Answers stay in `accent_lines`, so it can stop and go on, and a new `ingest` reuses
them without the model. It runs only when asked, because it needs the GPU.

Gmail also supports incremental updates through the same relay (`mac_relay.py gmail-login`). On
the Mac, an installed-app OAuth 2.0 loopback flow (`127.0.0.1:<free port>`) with PKCE (`S256`) and
scope `gmail.readonly` stores each account's refresh token in the macOS Keychain
(`org.saudade.relay.gmail`), copies the desktop client JSON to
`~/.config/contacts-relay/google-client.json` (`0600`), and tracks per-account sync state
(`history_id`, `last_date`, `since`) in `~/.config/contacts-relay/gmail.json` (`0600`), saving the
new checkpoint only after `rsync` succeeds. The first sync (and any run where `users.history.list`
returns HTTP 404 for an expired `historyId`, falling back to `last_date − 1 day`) pages through
`users.messages.list` (`q=after:YYYY/MM/DD`), capped at `2,000` messages per run so large
backfills spread gently across runs; later runs page `users.history.list`
(`historyTypes=messageAdded`). Raw messages have attachment payloads over 1 MB emptied (keeping
MIME headers so attachment counts remain accurate) and are written with Takeout-compatible
`From <decimal_gm_msgid>@xxx …`, `X-GM-THRID`, and `X-Gmail-Labels` headers to
`sources/relay/gmail/<account_slug>/<timestamp>.mbox`.

The relay's SSH key is restricted in `authorized_keys` to
`rrsync -wo sources/relay` (write-only into that folder); it uploads `pronto.json` (counts
only) last, and a systemd user unit (`contacts-relay.path`) triggers `contacts relay receive`
(imports sources and runs the fast chain under a lock, logging counts to `data/relay.log`). When a
`gmail` part arrives, `relay_inbox.receive` runs `ingest.ingest_incremental` and
`identity.identify_incremental` before the fast chain: new `.mbox` files not yet listed in
`meta["relay:gmail_files"]` are parsed with `mbox.parse_message` and appended in one transaction,
skipping messages already present (matched by `gm_msgid` or `Message-ID`) while merging their
labels into `message_labels`. `identify_incremental` updates `label_kinds`, `me`, `message_flags`,
`address_stats`, email `identities`, `signature_phones`, and `meta.identified_at` for only the
newly added or label-merged messages, without renumbering existing messages. A later full
`contacts ingest` reads Takeout `.mbox` files first and `sources/relay/gmail/**/*.mbox` after them
(recording `meta["relay:gmail_files"]`), so rebuilding from scratch preserves every relay message.

| Table | Purpose |
|---|---|
| `identities(kind, value)` | A way to reach or identify someone: `email`, `phone` (E.164), `whatsapp`, `signal`, `telegram`, `linkedin`, `facebook`, `instagram`, `twitter`, `icq`. Never deleted: IDs stay stable. |
| `cards` + `card_identities` | A contact card from a source: identities that the source itself groups as one person, with name, company, job title, city, birthday. `origin` = source name. |
| `chat_threads`, `chat_members`, `chat_messages`, `chat_media` | Messenger and social threads in one common schema (`source` = platform). `chat_messages.kind` distinguishes `text`, `voice`, `media`, `sticker`, `call`, `contact`, `deleted`, and `other`; `chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)` records voice duration and the content-addressed blob hash under `<sources>/voice/<aa>/<sha256>.<ext>` when the audio file is present. |
| `messages` & related tables | Email (Gmail), indexed from mbox files. Full `contacts ingest` writes into `*_new` tables and swaps them atomically in a single transaction at the end (`meta.ingest_state` = `running`/`done`); relay arrivals append new messages in one transaction via `ingest.ingest_incremental`. |
| `social_events` | Weak social signals: likes, comments, mentions, replies, follows, friendships, photo tags, event invites. |
| `photos` | Local photos per identity (`photos.py`, run at the end of `contacts import`): base64 `PHOTO` fields in address-book `.vcf` files (`http` URIs ignored), `sources/fotos/<kind>/<name>.<ext>` (`linkedin`, `twitter`, `email`, `phone`, …), and `Profile/` folders next to `ChatStorage.sqlite` in `sources/whatsapp/` and `sources/relay/whatsapp/` (matched via `ZWAPROFILEPICTUREITEM.ZPATH` or `<digits>-<timestamp>.<ext>`, resolving `@lid` via `ContactsV2.sqlite` and skipping groups, newsletters, and bots). Validates JPEG/PNG/WEBP headers up to 2 MB, stores content-addressed blobs under `data/fotos/<sha256[:2]>/<sha256>.<ext>`, prunes orphans, and serves authenticated images at `GET /api/people/<uid>/photo`. |

```sql
CREATE TABLE IF NOT EXISTS social_events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,        -- facebook | instagram | twitter | linkedin | signal | whatsapp ...
    kind TEXT NOT NULL,          -- friend | follow | follower | like | comment | mention | reply |
                                 -- retweet | tag | event | poke | endorsement |
                                 -- block | mute (user → person) | not_registered (left Signal)
    ts INTEGER,                  -- UTC epoch, NULL when the export has no date
    identity_id INTEGER NOT NULL,-- the other person
    direction TEXT NOT NULL,     -- out (user → them) | in (them → user) | mutual
    automated INTEGER NOT NULL DEFAULT 0,  -- 1 = produced by a bot/app, not the user (Twitter)
    ext_ref TEXT                 -- id in the source, for dedup
);
```

Shared cleanup helper: `db.clear_social(con, source)`.

An importer runs only when something it reads changed: its files, the preferences, the program
itself or what it looks up in the database (`sources._inputs_mark`, kept in `meta` under
`intake_fp:import:<source>`). Otherwise its rows stay as they are, and so does everything made
from them. An importer that starts reading something new from the database must add it there.
`contacts import --force` reads every source again.

### 2. Identity

- `people` is rebuilt by `contacts people` (union-find over identities backed by evidence).
- **`people.uid`** stays stable across rebuilds: `person_registry(identity_id, uid)` stores each
  identity's last `uid`; a rebuilt person inherits the `uid` carrying user actions (campaigns,
  contact log), or else the majority `uid` among its identities. A `uid` absorbed in a merge
  moves to `uid_alias` (old links keep working) and comes back if the user later splits the
  person. Web URLs and durable action tables reference `uid`. `person_merges` records why each
  person was assembled (which identities and what evidence).
- Evidence tiers, strongest to weakest: `owner` (user confirmed) · `card` (source grouped them)
  · `written` (the person wrote their own email, phone or ICQ number in a chat or signature) · `name` (same
  rare full name, or a name-only WhatsApp phone export matching a single entry in `agenda`) · `approx` (similar rare name linking a phone-only cluster to an email
  cluster) · `judge` (local model compared two mini-profiles). Exact `name` joins apply to
  rare full names with no conflict (two active chat phone numbers, or two address-book cards
  with different phones) and distinct from the user's own name; additionally, because a phone's
  WhatsApp export writes contact names straight from that phone's address book, a name-only
  WhatsApp export card (`("whatsapp", "name:...")` with a saved `name`) joins `agenda` when
  `agenda` has a single entry (or component) under that normalized name, stays apart when
  `agenda` has two or more distinct entries with that name, and always yields to user merge or
  split decisions (`link_decisions`). `people.merged_by` records the weakest evidence tier used.
- `link_decisions(a, b, same)` stores the user's word by identity: `same=1` forces a merge,
  `same=0` forbids any union that would put the two together. `owner_identities(kind, value,
  anchor, created_at)` stores identities added by hand by the user (currently `email`), anchored
  to an existing identity of that person so they enter the person even with no messages, follow
  `anchor` across splits, respect `Guard` ("different people"), and take effect immediately in
  `person_identities` before the next rebuild. In the web UI, **Same person**, **Different
  people**, **Split**, and **Merge** save immediately and take effect on the next people rebuild
  (`contacts people`, `contacts update`, or **Apply my decisions now**); the last decision can be
  undone.
- `owner_name(identity_id, name, created_at)` (`names_owner.py`, `POST /api/person/<uid>/name`)
  stores the user's chosen display name for any person, company/`outro`, or the user's own
  `is_me` record, anchored to an exclusive identity (`created_at` wins on merges; splitting
  restores each identity's row). It applies at the end of `contacts people` and immediately on
  save — updating `people.name`, keeping the computed source name in `people.name_auto` so
  clearing restores it on the spot, and invalidating `memoria`'s in-process name cache — while
  changing display, search, and sort order only: it never joins or splits identities, never
  flips `people.kind` when a chosen name contains business words (`orgs.py` reads
  `COALESCE(name_auto, name)`), and never overwrites `owner_gender` (automatic `gender.py`
  estimation may read the new first name). A saved-only contact explicitly named by the user
  counts as kept in `kinds.owner_kept`.
- The user record (`is_me`) comprises only the user's confirmed or Sent-derived email addresses
  (`identity.MINE`; addresses matching by name alone wait for the user's word, on the
  **Preferences** screen or with `contacts me --review`) and cards
  listing them. No `matches` candidate or signature rule ever merges someone else into the user,
  and the user's own phone or email listed on another person's card stays attached only to the
  user.
- Every full `contacts ingest` renumbers messages and email addresses: `contacts people` and
  `contacts matches` require `contacts identify` to have run since the last ingest
  (`meta.identified_at == meta.ingested_at`), and the `signature_phones` cache is rebuilt once
  per full ingest. Incremental relay ingests (`ingest.ingest_incremental` +
  `identity.identify_incremental`) keep existing message and address IDs intact and update
  `message_flags`, `address_stats`, `signature_phones`, and `meta.identified_at` in place.
- What joining people asks of the mail (who signs with which name, who writes from which
  addresses, which contacts a text mentions, the languages and the gender it speaks of) is kept in
  small `mail_*` tables (`mailfacts.py`), so that a text is read once and not at every step.
  Triggers on the mail tables forget what changed. Without them the same questions go to the mail
  itself and give the same answers, only slower.
- `match_candidates` holds pairs of people who *might* be the same person, with evidence details
  and the local judge's probability; **Review** shows uncertain pairs to the user (people only:
  any pair with a company on either side is excluded from review and counts).
- The local judge reads each pair by its two identities and the address-book entries that
  carry them (names, e-mail addresses, LinkedIn or Facebook contact since, years per channel,
  a few lines written), never by the people they are in now, so it also reads the pairs the
  user already decided and its answer means the same before and after a verdict.
  Besides names, accounts, periods and a few lines, it reads what surrounds each side, when
  there is any: group titles, how the emails usually end (signatures), who else is in them,
  their subjects, and whether other people in the base could answer to the same name. The
  people of the pair itself are never listed, so a pair reads the same before and after a merge.
- `resolve_calib.py` learns from the user's verdicts (shallow boosted trees over the stored
  features, the judge's answer, and what each side does: who writes to whom, when, in which
  e-mails and groups). An address a LinkedIn profile only lists in its contact window is not
  counted as part of a side, so such a profile still reads as "a profile", not as a second
  correspondent. Its cutoffs are measured out of fold on decided pairs weighted to look
  like the pairs still waiting. Pairs below the low cutoff leave the queue as "probably
  different"; pairs above the high cutoff merge by themselves when the user turns on
  `review_calib_auto_merge`, and are listed in **The system merged** with undo. The cutoff moves
  a little at each training, so a pair already merged is undone only when its score falls 0.04
  below it (`CALIB_KEEP_MARGIN`) or new evidence speaks against it. Pairs at
  least `resolve.LIKELY_BATCH` likely are also offered in **Review → In bulk**, a list where
  every row starts as "same person" and the user flips only the wrong ones.
  It also counts the rivals (`resolve_calib.Names`: other people whose full name would fit) and
  whether one side's own words name the company in the other's profile. The score is the
  average of shallow boosted trees and a forest of random ones.

#### Person or company (`kinds.py`)

The system exists to reach people. Every row in `people` is classified as `pessoa` (person),
`organizacao` (company, shop, bank, institution, service desk, or automated sender that is not
a mailing list), or `outro` (bot/automated agent, user-set only); mailing lists never enter
`people` at all (`email_lists`). One function decides (`kinds.decide`), in priority order:

1. the user's word, stored by identity across rebuilds: an explicit **It's a person** /
   **It's a company** / **Neither person nor company** choice (`owner_kind(identity_id, kind,
   created_at)`, newest wins); otherwise user-assigned roles (`tags.is_not_a_person`:
   `nao_pessoa` or `organizacao` → company; any personal role → person). A newer role that
   contradicts an earlier `owner_kind` supersedes it;
2. otherwise `person_org` with `p ≥ 0.6` (populated by the local model, business-name and
   service-desk address rules, and the personal-name guard); a verdict on an exclusive identity
   applies to that entity, whereas a verdict on a shared identity (such as a household landline)
   applies only to entities lacking an exclusive verdict of their own;
3. otherwise, person.

`contacts people` runs the deterministic name rules on unjudged contacts, and `closeness.build`
(at the end of `contacts people` and `contacts orgs`) — as well as immediate UI actions —
persists the result in `people.kind` and `people.kind_by` (`dono`, `modelo`, `regra:nome`,
`regra:e-mail`, or empty). Every people query filters with `kinds.PERSON_ONLY`
(`p.kind = 'pessoa'`; `data.PERSON_ONLY` in the web layer): **People** search and tables,
**Home** counts, **Map**, closeness rankings, **Circles**, relations, campaigns, role estimates
and queues, **Review** queues, topic profiles, story selection, and **Ask**. Batch jobs that
may run against verdicts newer than the cached column (circles, relations, campaigns, profile
builder) call `kinds.decide_all`, computing the exact same rule on the spot.

**Home** layer counts (`kinds.layers`, aggregate SQL only) partition all people into mutually
exclusive layers that add up to the total: talked with (two-way email or direct chat), you
wrote with no reply, they wrote with no reply from you, shared groups/lists only, saved
contacts only (address book, LinkedIn, social networks); companies and mailing lists are shown
separately. `contacts people` and `contacts stats` print the same layers. By default, **People**
(`GET /api/people`, `scope=known`) shows only known contacts — those in `kinds.KNOWN_LAYERS`
(`conversou`, `so_voce`, `so_elas`, via `kinds.known_condition`) or carrying a positive
identity-anchored user decision (`kinds.owner_kept`) — while keeping everyone else stored in the
database and accessible via `scope=all`, text search (`q`), an explicit `layer` filter, or the
`people_list_everyone` preference.

### 3. Understanding

| Component | Module | Output |
|---|---|---|
| Unified contact stream | `interactions.py` | `interactions(person_id, ts, day, channel, direction, chars, thread_ref, kind)` — email, chats, calls (including spoken character length from `voice_transcripts` for transcribed voice messages); derived with it: `interaction_channels` (per person and channel), `interaction_years` (per person and UTC year: days, messages, calls, first and last contact) and an index by month-day (`substr(day, 6)`) |
| Closeness today / at peak (model-free, 0–100: each message capped at `closeness_message_cap_words` so long messages weigh no more than medium ones; two-way days or days answered within `closeness_reply_days` count in full while unanswered owner-only or person-only days weigh `closeness_one_way_out_pct` / `closeness_one_way_in_pct`; `today` fades with `closeness_half_life_months` and silence, balanced by recent age-discounted share, while `peak` scores the heaviest two-year window with lifetime balance; `closeness.yearly` evaluates each year-end strictly from history up to that day) | `closeness.py` | `closeness` |
| Main conversation language (daily votes; last 3 years win when sufficient; sure with three or more days of text, or with one or two agreeing days of real text; likely with one or two agreeing days of little text, or when only all the short days together say it; the profile, the People filter and Ask say a likely answer as likely, drafts and groups use a sure one) | `languages.py` | `person_language(person_id, lang, share, n_words, …)`, rebuilt alongside people |
| Person's gender (`f` / `m` or not identified; Step 1, no model: combines the embedded public first-name census/registry table in `src/contacts/namedata/` — built by `tools/build_names_data.py`, see [NAME_SOURCES.md](NAME_SOURCES.md) — resolved across countries by `person_language`, phone/card country, `default_region`, and `data_languages`, the name-ending fallback strictly for names absent from the table, first-person gendered self-reference in `messages.body_new` and chats, the owner's 1-to-1 greetings, card honorifics/suffixes, and gendered kinship; companies and the owner never receive a row; sure vs. likely, cached by identity signature in `person_gender_cache`, and emptied when `estimate_gender` is off) | `gender.py` | `person_gender(person_id, gender, sure, confidence, source, n_sources)` (+ user overrides in `owner_gender`), rebuilt alongside people |
| Person's place (country, region, city, and coordinates; Step 1, offline and no model: matches free-text places and offline `phonenumbers.geocoder` prefixes against embedded GeoNames CC BY 4.0 cities/regions/countries and Natural Earth 1:110m shapes in `src/contacts/placedata/` — built by `tools/build_places_data.py`, see [PLACE_SOURCES.md](PLACE_SOURCES.md) — combining address-book/X/ICQ cards, LinkedIn `contact_info.jsonl` `location`, GitHub/Gravatar `location`, and phone numbers; phones and lone ICQ cards stay likely on their own (an ICQ card backed only by a phone of the same country stays likely too; a phone of the same city or region confirms it), agreeing sources raise certainty, two phones from different countries with nothing else stay undecided, and companies and the owner never receive a row; `since_year` and `until_year` stay `NULL` for Step 2) | `places.py` | `person_place(person_id, country, region, city, lat, lon, source, confidence, n_sources, since_year, until_year)`, `person_place_evidence` (+ user overrides in `owner_place`), rebuilt alongside people |
| Roles with probability and period | `tags.py` | `person_tags` (+ user overrides in `profile_overrides`) |
| Estimated roles for everyone (rules + fast classifier, no LLM) | `roles_estimate.py` | `role_estimates` |
| Company vs. person verdicts | `orgs.py` | `person_org` |
| Company vs. person final decision | `kinds.py` | `people.kind`, `people.kind_by` (+ user choices in `owner_kind`) |
| Topics | `topics.py` | `topic_clusters`, `person_topics`, `person_vectors` |
| Correspondence notes (reader pass) | `story_notes.py` | `story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)` — content-addressed dated notes over ~24k-char blocks |
| Relationship story (writer + checks) | `story.py` | `person_story` |
| Correspondence & year sheets for Ask | `sheets.py` | reuses `story_notes` across active contacts (`≥ sheets_min_messages` 1-to-1 messages in a year), stores content-hashed annual summaries in `year_sheets(year, lang, model, input_hash, text, sentences, created_at)`, and indexes passage-grounded notes (`sheet_notes`, `sheet_notes_fts`, `sheet_years`) in `data/memoria.db` |
| Email deliverability | `deliverability.py` | `email_status` |
| Relationship circles | `circles.py` | `circles`, `circle_members` (+ user edits in `circle_overrides`) |
| Your lists (user-curated groups with keyword/circle suggestions and imported email lists, closest first; imported addresses nobody has wait in a queue with name-based candidates, to be linked to a person or set aside) | `lists.py` | durable user tables: `owner_lists`, `owner_list_members`, `owner_list_addresses` |
| Relations between people (couples, family, colleagues) | `relations.py` | `person_relations` (+ user answers in `owner_relations`) |
| Profile (dossier) | `dossier.py` | on-demand dictionary (contract below) |
| Ask your archive (pilot; `docs/PERSONAL-MEMORY.md`) | `memoria.py` | `data/memoria.db` (separate from backups): `passages` (~1,500-char email chunks and chat sessions split at 2 h of silence, including non-empty voice transcriptions formatted as `"{speaker}: [áudio transcrito] {text}"` and sentence-split with repeated prefix when longer than `CHUNK_CHARS`; stable keys, SQLite metadata headers, incremental by `text_hash` for FTS and `body_hash` — without chat speaker prefixes — for vector validity), `passages_fts` (accent-insensitive FTS5), `vectors` (dedicated search vectors per model/prefix setting; separate from topic `units`), plus `sheet_notes`, `sheet_notes_fts`, and `sheet_years` synced by `sheets.py`; durable user verdicts in `ask_verdict` (`contacts.db`) |

`story_notes.py` and `story.py` split relationship stories into two local-model roles so a fast
MoE reader can process the whole archive once while a denser writer crafts the prose:

1. **Content-addressed block notes (`story_notes.py`)**: a person's full one-on-one
   correspondence (`classify.snippets` with giant single items capped at 16,000 chars) is cut
   into deterministic chronological blocks of up to 24,000 characters that never cross into the
   open current year (adjacent small closed years under 8,000 chars merge deterministically),
   so new messages only alter the last block. Above `PERSON_CAP_CHARS` (300,000 characters),
   the budget is partitioned across active years with a 6,000-character per-year floor,
   preferring snippets carrying relationship cues (`evidence.cue_patterns`) and longer
   messages within each year. `story_reader_model` extracts dated factual notes (events,
   projects, trips, work, family mentions, who said what, and named third parties, without
   inferring kinship, romance, or partnership), stored in `story_notes` under the SHA-256 of
   `(VERSION, model, lang, block_text)` so merges, splits, and person renumberings reuse every
   previously read block. The reader sees every message of the block numbered (`#12`) and ends each
   note with the numbers it came from (`(#12, #15)`): `split_refs` reads them back and
   `Block.stamps` says when each line happened, so a note can be traced to its messages. The
   story's writer gets the notes without the numbers (`without_refs`). Assembled notes exceeding 32,000 characters are condensed by decade
   (also cached in `story_notes`). Orphaned notes are pruned only after a complete,
   failure-free pass, keeping active block hashes for both story people and sheet-eligible
   contacts (`story_notes.active_hashes`).
2. **All relationship sources & proportional prose (`story.py`)**: alongside the block notes,
   the writer prompt includes (each with its own cap and omitted when empty): user career and
   user-stated roles/kinship/notes (`profile_overrides` and `owner_relations`), address-book
   and social cards, public bios (`twitter_profiles` and `person_enrichment`), classifier role
   guesses, relationship circles, people in common and third-party relations (user-confirmed as
   fact; rules/deductions with `p ≥ 0.8` as guesses), closeness and yearly counts, resumptions
   after ≥ 1 year of silence, non-automated `social_events` by year, frequent topics, shared
   groups with dated samples of what the person wrote in them explicitly labeled `"em grupo"` /
   `"in group"` (never one-on-one), and the earliest recorded conversation. Target length
   scales with history depth from 80–150 words (1–2 paragraphs) up to 300–450 words (3–5
   paragraphs), weighing the present most and closing with current contact; `_clean` and the
   Profile UI preserve paragraphs.
3. **Verification & freshness**: after guarded-claim (`familia`, `romance`, `socio`), length,
   and deterministic date/year checks against the input (retrying once on violations),
   `story_reader_model` checks every sentence with `evaluate.noul`; sentences scoring `p < 0.3`
   (or citing an unbacked date) are removed, and removing more than a third sets the
   `pouco_apoio` alert (shown on Profile and withheld from campaign drafts, which also strip
   any sentence matching `evidence.is_sensitive`). An existing story is never deleted before
   its replacement is ready. Routine daily messages within the same quarter and block adding
   fewer than `RELEVANT_NEW_CHARS` (4,000 characters) keep the story current; a new block,
   `tags.still_key` rollover, role/note/kinship edit, name/card/bio/circle/relation/resumption
   change, or identity merge/split marks it outdated (`contacts story --outdated`,
   `contacts status`, `contacts story --status`, and **Sources** > **Stories**, computed with
   zero model calls). When `story_auto` is enabled, `contacts update --no-gpu` refreshes
   outdated stories at the end if local Ollama responds and continues without error if offline.

`sheets.py` (`contacts sheets` / `contacts fichas`) extends those dated correspondence notes beyond
the top `story_people` so **Ask** can answer year-wide, multi-year, and relationship-evolution
questions while citing the real messages behind every claim:

1. **Shared block reading across active contacts**: every real person (`kinds.PERSON_ONLY`) with at
   least `sheets_min_messages` (default 20) one-to-one messages in any single UTC year is eligible,
   ordered closest first (`MAX(today, peak × 0.6)`). `sheets.read_sheets` calls
   `story_notes.prepare_person` / `read_person_notes` with the exact same `story_reader_model`,
   language, prompts, and `block_hash` as `story.py`, committing block by block so runs are
   interruptible and resumable (`--limit N`, `--minutes M`, or `--status` reporting counts and a
   time estimate from measured `meta.sheet_block_seconds`). Every block read for a story serves Ask,
   and every block read for Ask serves a future story with zero duplicate model calls.
2. **Code-only grounding to message passages**: at the end of `memoria.index()` (never while Ask
   answers), `sync_memoria` (rules in `sheet_proof.py`) takes the line numbers the reader wrote at the end of each note
   (`(#12, #15)`), and links each line, by channel and time, to the person's `passages` that hold it.
   Among the parts of a long e-mail, or the hours of one day of chat, the passage closest to the
   note's words comes first, and a second one stays only in a tie (several parts with no word in common
   prove nothing). A note keeps no proof
   (`backed = 0`, left out of `sheet_notes_fts` and never shown) when a number points nowhere, a line
   falls outside the note's dates, or the note and the clauses that speak of the same thing disagree
   on a "not" (`_denied`). When a new message changes a person's last block, the notes of the old
   block stay until the new one is read, without those of days another block already tells; a note
   whose messages now belong to someone else goes, and a joined person's notes follow the join.
3. **Content-hashed year sheets**: for each active year, `sheets.write_year_sheets` asks
   `story_writer_model` for a short factual summary (`year_sheets` in `contacts.db`, projected to
   `sheet_years` in `data/memoria.db`) built from the backed notes of the year's most present people
   and short dated samples of its busiest group chats (explicitly marked `"em grupo"` / `"in group"`,
   splitting large years into chronological parts). Closed years cache by input hash and rerun only
   if an underlying note, its messages or a group sample changed; the open year, and a year that still
   has people to read, are written at most once a week (the latter only with notes from five people).
   A reply with no valid source leaves the summary that was there, and is asked again only when the notes change. Every sentence must carry valid `[N1, N2...]`
   note references (resolved to existing `passage_keys`) and pass date and guarded-claim checks; any
   sentence without valid passage proof is cut in code.

`memoria.py` answers natural-language questions. Count and date questions ("first time", "how
many", "how many messages did Ana send me", "how many times did Beto call me", "in what year",
"who did I talk to most", "owed replies", optionally scoped to a date range) go directly to SQL
via fixed tools (`find_person`, `person_timeline`, `count_messages`, `last_conversations`,
`owed_replies`), while a person's conversation language, city, and birthday come from
`person_language` and their contact card. Open-ended questions run hybrid search (FTS5 +
vectors fused with RRF, with dates and people parsed in code) and pass retrieved snippets to
the local model, which can only cite passage keys returned by tools (`search_messages`,
`read_passage`) or answer that nothing was found. A question with no subject of its own
(`sheets.is_wide_or_relationship`: "how was 2009", "how did my friendship with … change"; not "what
did … give me in 2009", "our last conversation" or "when did …") is told as a story, under its own
rules (`SYSTEM_WIDE`): `_open` places matching `sheet_years` and backed `sheet_notes` in chronological order
(`NOTAS DO PERÍODO`) ahead of `TRECHOS` and blends their supporting passages into the pool;
every other open question reads what the search found, with at most four `NOTAS RELACIONADAS` whose
messages come beside those results, never in their place. Only messages inside the question's period,
channel and person count. Any `[Nk]`
handle the model cites resolves in code to its underlying `passages` keys (never citing the note
itself, and rejecting invalid codes); when an archive has no notes yet, prompts and behavior are
unchanged. If the local model is unavailable, search
reports what it looked for without summarizing; without vector embeddings, it falls back to
keyword search. On **Ask** (`#/ask`, `web/memoria_api.py`, `views/ask.js`), the screen draws
immediately from cached SQLite status counts (`(vectors_version, indexed_at)`) before probing
Ollama; when meaning search has no vectors yet (or is incomplete in the active setting), it
explains in plain words what meaning search adds, how many passages exist, and the measured time
remaining (`vectors_rate` in `memoria.db`), lets the user download a missing embedding model
through `POST /api/intake/ai-pull`, supports cooperative stop and incremental resume
(`X of Y passages`) while keeping word queries responsive (and keeping meaning search active
during words-only reindexes), offers to switch from an older active vector model to the current
default while keeping `meta.vector_space` and meaning search on the active setting until the new
one finishes, and places discrete right/wrong buttons (`Certa` / `Errada`, plus an optional
one-line expected answer preserved across new wrong answers and a collapsed **Marked questions**
list with `Ask again` and `Remove`, deduplicated by `live_uid` across merged people) under every
answer, recording the server-held answer in `ask_verdict` (`contacts.db`).
`contacts memory evaluate` benchmarks the pilot (and, with `--with-model` / `--com-modelo`,
re-runs marked questions from `ask_verdict` to count how many right ones with citations still
cite at least one of the same passages — reporting citationless right ones apart — and how many
wrong ones changed their answer, counting model failures separately) and prints aggregate counts
only.

Questions for people by something only their messages tell ("who has done a silent retreat",
"friends who like jazz", "people who work in film and live in Lisbon") go to `subject_people.py`:
`memoria._by_subject` sends there a question that asks who and has words no filter of `people_query`
could place. Words and meaning rank the passages with the same weight, each person keeps their three
closest ones (in a group, only who wrote about the subject counts), the filters that were read still
apply (`people_query.find(uids=…)`), and the local model answers one yes/no question for each of the
40 closest people. Whoever it confirms is listed with the message that says it and the line to
read; whoever only used the words is named apart. When nobody is confirmed, a question that was not
plainly for a list goes back to the usual answer, after 20 people.

**Dated facts** (`life_facts.py`, `contacts facts`) come from the same notes. The local model sorts
each person's notes, 24 at a time, into jobs, studies, homes, trips, and family events, of that
person or of the owner; code drops what the note does not name, what is only planned, and a year
the note does not give. Events of one fact join into one line with a beginning and an end, a move
closes the home before it, and a yes/no question drops a line its messages do not show. Readings
and checks are kept by hash (`note_facts`, `fact_checks`) and saved one by one, so only new notes
ask the model and nothing waits for the database meanwhile; the result is `life_facts`. What
everybody's messages tell about the owner (`life_events`) joins into the owner's own line, kept
with an empty `uid`. The owner's word (`owner_life_fact`: right, wrong, or their own version) is
stored by identity together with the fact it speaks of, and finds that fact again by kind, name and
time when more notes change its words or dates; a fact the owner confirmed stays even if the notes
stop telling it. **Profile** shows the line with its messages, and `life_facts.answer` tells "when
did Ana change jobs" or "where have I lived" from it with no model. It answers only when every word
of the question is understood or is in the fact, so anything else goes to the usual answers.

**Research in depth** (`research.py`, `POST /api/memory/ask` with `deep: true`, `contacts memory ask
--deep`) is offered under an answer that one search gave. The local model writes up to five more
searches in the words people would have used, with years when it knows them; each search reads
eight passages before any reads more, and the ones that gave something read a second handful. From
each handful the model keeps short findings with the codes of their passages; code drops a finding
with no valid code, and a yes/no question drops one its messages do not say. Findings may ask for
more searches (12 searches and 14 handfuls at most, about six minutes). The answer is then
written from the numbered findings alone: a sentence with no finding behind it is cut, so is one the
messages of its findings do not say, and its `[n]` point at those messages. The screen shows the search being made, can stop it (the answer then uses what
was found) and lists the path afterwards. It runs in a queue of its own (`DEEP_JOBS`), so nothing
else waits for it, and goes on while other pages are open. Its right and wrong marks are kept apart
from those of the quick answer to the same question.

People-list queries ("a list of 100 emails of people I sent more than 3 messages to and who
sent me more than 3", "the 200 closest people who speak Portuguese", "the most important person
in my life today") route to a dedicated fixed tool, `people_query.find`, backed by typed
filters (min/max sent, received, or total messages; channel: all, email, chats, or a specific
app; date range; a channel or period with no explicit count requires at least one message
there; circle; role or excluded role via `tags.effective_roles`; primary conversation language
or excluded language via `person_language`; gender (`f`, `m`, `none`) via `person_gender` for
the **People** filter; last contact before/after a date and first contact
within a period across messages and calls; organization by name, email domain, or card; city
and birthday from cards; `has_email`; limit up to 500; sort by closeness, volume, received,
sent, fewest messages, most recent contact, earliest contact, or name) — never LLM-generated
SQL.
Deterministic rules parse the question first (`people_query.parse`: "more than 3" → ≥ 4, "at
least 3" → ≥ 3, "never replied" → 0 received, "each way" → both sides, "exchanged" → sum, "who
wrote to me today" → ≥ 1 received today; "closest person" → top 1 by closeness with explanation
and runners-up; bare "today" with no count or messaging verb → today's closeness rather than a
date filter). Each rule blanks the tokens it consumed; remaining non-stopwords become `unused`.
Whenever unused words or numbers remain, or no rule matches a non-content question, the local
model receives only the question, today's date, and the filter schema (`memoria.PLAN_SCHEMA`)
and returns a JSON plan validated and clamped via `people_query.from_plan`. Confident rule
readings take precedence; the model fills in unparsed constraints and may only replace or drop
weak rule guesses (such as a bare "today" or "a long time ago"), reporting anything dropped
(`people_query.merge`). A person matched by rules (or pinned by the current Profile page) stays
the subject; any person named in the plan is resolved in code. Leftover words clear from
`unused` only when a plan filter accounts for them (e.g., city, nationality → language, holiday
→ period): an empty `nao_usei` field from the model never silences leftover words.
Message counts use the same `interactions` stream as closeness and Profile (personal email and
one-on-one chats, excluding calls and group chats): asking for "emails" as output still counts
all channels unless narrowed by "sent 3 emails" or "by email". Displayed addresses use
`deliverability.best_email` (never a known-dead address). Companies, the user, and mailing
lists are excluded; people who must not be contacted (`campaigns.excluded_people`) appear
flagged with the reason and are excluded from **copy emails**. Every response starts with
`"I understood: …"`, flags model-parsed filters with `"Read by the local model: …; check it"`,
and warns on `"Not used: …"`. A question whose sole constraint could not be parsed refuses to
dump an unfiltered list of everyone.

#### Profile contract (`dossier.build(con, person_id) -> dict`)

```json
{
  "uid": "p7f3a9c2", "person_id": 123, "name": "…", "aliases": ["…"],
  "is_me": false, "is_org": false,
  "identities": [{"kind": "email", "value": "…", "sources": ["gmail", "agenda"],
                  "first": "2004-03-01", "last": "2019-05-02", "n_in": 12, "n_out": 10,
                  "status": "active|valid|stale|dead|unknown", "status_reason": "…"}],
  "facts": [{"field": "org|title|location|birthday|language|gender|website|education|bio",
             "value": "…", "source": "linkedin|agenda|signature|phone|model|facebook|twitter|owner|github|website|name|name_ending|greeting|kinship|messages", "url": "https://…|null",
             "confidence": 0.9, "when": "2015–2019"}],
  "closeness": {"today": 41.2, "peak": 77.0, "peak_from": "2013-04", "peak_to": "2015-04",
                "first_day": "2004-03-01", "last_day": "2025-10-02", "days": 812},
  "timeline": [{"year": 2014, "email": 34, "whatsapp": 120, "signal": 0, "telegram": 0,
                "linkedin": 0, "facebook": 0, "twitter": 0, "calls": 2, "words": 5400}],
  "rhythm": {"curve": [{"year": 2014, "score": 52.1}],
             "initiations": {"me": 12, "them": 18, "total": 30, "pct_me": 0.4, "pct_them": 0.6, "window_years": 2},
             "reply_time": {"me_sec": 5400, "them_sec": 7200, "me_n": 40, "them_n": 38,
                            "window_years": 2, "from_year": 2025, "to_year": 2026}},
  "roles": [{"tag": "socio", "label": "business partner", "p": 0.94, "p_current": 0.1,
             "when": "passado|hoje|sempre", "source": "model|owner"}],
  "owner_said": {"relation": "…", "roles": {"amigo": "atual"}, "note": "…"},
  "groups": [{"source": "whatsapp", "title": "…", "n_members": 12, "last": "2023-01-02"}],
  "mutual": [{"uid": "…", "name": "…", "n_shared": 5, "today": 12.5}],
  "topics": [{"label": "artificial intelligence", "share": 0.31}],
  "story": {"text": "…", "model": "…", "updated": "2026-11-22"},
  "social": [{"source": "facebook", "kind": "friend", "n": 1, "first": "2009-05-01"}],
  "reach": [{"channel": "email", "value": "…", "score": 0.8, "why": "…", "link": "mailto:…"}],
  "merge": {"evidence": "card|written|name|approx|judge|owner|null", "n_identities": 4}
}
```

Fields without data are returned empty (`[]`, `null`), never omitted.

`rhythm.curve` gives end-of-year closeness on the exact same formula and scale as
`closeness.today` (`closeness.yearly`, anchored to the reference timestamp saved in `meta` by
`closeness.build`), ending at today's score; it is empty for unranked contacts. `reply_time`
reports its window: the last 2 years (`window_years`) when enough replies exist, or the full
`from_year`–`to_year` span otherwise.

### 4. Action

- `campaigns(id, created_at, title, kind, url, body, language, status)` — a piece to share
  (article, video, book, event) or an outreach goal (reconnecting, Substack invitation).
- `campaign_people(campaign_id, uid, tier, score, reasons, channel, address, draft, status,
  updated_at)` — who is suggested, why, on which channel, the draft text, and workflow status
  (`sugerido → aprovado → enviado → respondeu → aceitou`, or `pulado`). Only `aceitou`
  (explicit consent, revocable at any time) is included in Substack CSV exports.
- `campaign_versions(campaign_id, language, title, url)` — alternate-language versions of the
  same piece; each recipient gets the version matching their conversation language with the
  user (falling back to `shared_language` when they do not speak the user's primary language,
  or else the original).
- `contact_log(uid, ts, channel, campaign_id, note)` — every recorded outreach contact, used to
  enforce cooldowns.
- `do_not_contact(identity_id, reason)` — durable per-identity exclusion list.
- Roles everywhere (Profile, lists, stories, campaigns) follow one rule,
  `tags.effective_roles`: if the user set roles for a person, use exactly those; else use the
  latest local-model classification; if neither exists, show estimates with `p ≥ 0.7`
  (`contacts estimate-roles`) labeled as `"likely"` without treating them as permission (except
  that an estimated past romantic relationship still excludes the person from campaigns).
  Role vocabulary: `familia` (family), `amigo` (friend), `relacionamento` (partner), `socio`
  (business partner), `equipe` (team: worked *for* the user), `colega` (colleague: worked
  *with* the user at the same company, project, or lab), `academico` (academic),
  `relacao_de_negocios` (business contact: client, buyer, partner, investor, vendor),
  `prestador_de_servico` (service provider), `conhecido` (acquaintance), `nao_pessoa` (not a
  person). Contacts emailing from a workplace domain during the user's years there are
  estimated as `"likely colleague"`; legacy CLI role names `colega_de_trabalho` and `cliente`
  map to colleague and business contact, while user-assigned `equipe` stays `equipe`.
- Selection formula: `score = topic_relevance × tie_strength × channel_reach`, split into three
  bands: **close** (`proximos`, direct personal outreach), **reconnect** (`reconectar`, once
  close with shared topic interest), and **topic matches** (`relevantes`, lighter tie with
  strong topic fit). Automatically excluded:
  - companies (`kinds.py`), which never enter candidate pools;
  - anyone marked `do_not_contact`;
  - accounts blocked or muted by the user (Twitter, Signal, WhatsApp) when
    `blocked_as_do_not_contact` is enabled (default: `true`);
  - former romantic partners — including `"maybe"` guesses and unverified romance tags until
    the user decides — when `exclude_past_romance` is enabled (default: `true`);
  - people who never replied (`exclude_never_replied`) or who left
    `campaign_max_unanswered` (2) campaign messages unanswered;
  - anyone contacted within `campaign_fatigue_days` (30) days (close contacts and family
    excepted);
  - people with no working channel (dead emails and no phone or messaging profile).
- Channels (restricted to `campaign_channels` minus `apps_left`): email (excluding dead
  addresses; weak ties require recent proof of life), WhatsApp (requires a WhatsApp-sourced
  number), Signal, Telegram, and LinkedIn; SMS/iMessage is offered only for close contacts
  lacking any other channel. Messengers rank higher when active within the last 2 years (Signal
  wins ties); for weak ties, email ranks ahead of messengers.
- Drafts are generated by the local model in the language the pair actually uses, referencing
  shared history. The user edits and sends each one: email (`mailto:`), WhatsApp
  (`https://wa.me/<number>?text=<draft>`), and SMS links open pre-filled; Signal and Telegram
  copy the draft to the clipboard and open the app.

#### Groups (`campaign_groups.py`)

Sometimes sharing a piece in a small active group chat (family, close friends) makes more sense
than messaging each member separately. Alongside individuals, each campaign suggests **at most
`max_groups` (3) group chats** (WhatsApp, Signal, Telegram, Messenger; respecting `apps_left`
and `campaign_channels`) only when every condition holds:

- the user genuinely participates: wrote there at least 5 times in the last 6 months;
- the group is active (a message within 60 days), has 2 to 60 other members, and is a real
  conversation rather than an announcement feed (at least 2 other members wrote in the last 6
  months);
- the piece fits: at least 30% of members (and at least 2) share topic relevance with the
  piece, or — for a personal piece (article, video, book, event) — a majority of members are
  family, friends, or close/present today;
- no member is marked "do not contact", blocked/muted, or a past romantic partner (otherwise
  the group is held out with the reason);
- the group has not received another campaign within `group_fatigue_days` (60) days.

Groups rank by matching members × active user weeks. Reconnect campaigns are strictly
individual (no groups). Active user groups that fail a check are recorded with their reason in
`campaign_group_left_out(campaign_id, thread_key, source, title, n_members, reason)`.

`campaign_groups(campaign_id, thread_key, source, title, n_members, n_relevant, reasons,
status, draft, updated_at, score, members, edited, draft_hash, draft_model, language, sent_at,
note)` tracks `sugerido`, `enviado`, or `pulado`, with `members` storing member `uid`s at
suggestion time. Marking a group as sent writes a `contact_log` entry for every member (note
`grupo:<key>`, counting toward the 30-day cooldown) and skips their untouched individual rows
(`sugerido`, unedited, not manually added) with `campaign_people.via_group`. Undoing removes
those log entries and restores the individual rows unless another sent group in the campaign
also covers that person. Individual cards for members of a suggested group note that they are
also in that group.

`thread_key` stays stable across imports (unlike `chat_threads.id`): WhatsApp group JID
(`…@g.us`), Facebook thread folder name (consistent across `inbox/`, `archived_threads/`, and
`message_requests/`), SHA-256 prefix of Signal's group master key (`sources.signal_group_ref`),
or Telegram chat ID; when none exists, `source + title` (falling back to the transient import
ID if untitled). If a stored key disappears, it follows a uniquely titled group from the same
source.

Group drafts come from the local model (`:cloud` refused): 2 to 4 light sentences, no member
names or private history, a single link, in the group's recent language (or the piece's
language).

### 5. Interface

`contacts web` runs an HTTP server bound strictly to `127.0.0.1` with zero external assets (no
CDN fonts or scripts). An access key is generated next to the database
(`data/contacts.db.web.key`, mode `0600`; the demonstration base uses its own key) and printed in
the startup URL; requests without it are rejected. Restarting the server preserves open browser
sessions; deleting the key file rotates the token. Every screen has a **Comment** button
(`system_feedback`), and every profile fact, topic, and story has right/wrong buttons
(`owner_feedback`, keyed by item hash rather than raw text). A comment is the person's own
note: it stays in the local database and is sent to nobody. **Review** > **Quality** lists the
comments, where they are copied, marked as resolved and erased (with Undo); `contacts feedback`
lists them in the terminal, and `contacts feedback --stats` prints aggregate counts.

**Quick pages.** An answer that weighs the whole archive (Home, the map, the lists to review) is
kept in memory until a commit, a preference, the language or the day changes it
(`route(..., kept=True)`, `web/memo.py`). Such a route may depend only on those: never on running
jobs or on files. After a restart the file is not in the computer's memory, and a page that asks
for small pieces all over it would wait for the disk, so the server reads the bases from end to
end in the background (`web/warm.py`), which takes a second or two. It never closes them while the
program lives: closing a file drops every SQLite lock the program has on it. A question about
dates and senders goes to the short rows of the mail (`mailfacts.lines`), not to the texts.

A page never waits for a job that is writing. When messages arrived since the contact stream was
made, a request reads the stream of a moment ago and the new one is made in the background
(`interactions.for_a_page`, set by the server for every request); the answer is made again as soon
as it is there. Only when the people were rebuilt does the page wait, because their numbers changed
and the old stream would show one person's messages on another's page. Jobs and commands always
get the whole stream first.

Screens: **Welcome** (`#/welcome`, `#/sources/add`), **Home**, **What's new**, **People**, **Messages**, **Profile**, **Map**, **Places**, **Rewind**, **Circles**, **Ties**,
**Companies**, **Review**, **Outreach**, **Ask**, **Lists**, **Sources**, **Preferences**.

**First-run intake** (`#/welcome`, `#/sources/add`, `intake.py`, `web/intake_api.py`, `views/welcome.js`):
lets non-technical users bring in archives without touching a terminal.
- `intake.CATALOG` lists the offered sources in order (`gmail`, `contacts`, `linkedin`, `facebook`,
  `twitter`, `telegram`, `signal`, `whatsapp`, `icq`), with translated step-by-step guides and
  export URLs.
- `PUT /api/intake/upload?name=<name>&hint=<kind>` checks `Host`, access key, `Origin`, main-base
  guard (`updates_api._main_base()`), and free disk space (`shutil.disk_usage`, requiring ~2.5×
  zip size for Gmail Takeout), then streams the raw body in 2 MB chunks directly to
  `data/intake/<token>.part` (never into RAM, bypassing the 1 MB JSON `POST` cap). Dropped uploads
  or `Content-Length` mismatches delete `.part` immediately, and `make_server` removes orphaned
  `.part` files on startup.
- `intake.recognize` identifies the source by inspecting internal archive entries and magic bytes
  without full extraction (zip central directory + header samples, SQLite `sqlite_master`,
  `BEGIN:VCARD`, Telegram JSON keys), returning structured reason codes (`not_a_zip`,
  `no_mail_in_takeout`, `takeout_part`, `facebook_json`, `unzipped_takeout`, `unknown`, …) when a
  file does not match.
- `POST /api/intake/accept` calls `intake.place`, moving the staged file to its canonical target
  with sanitized names (never using paths from inside an archive): `contacts`, `whatsapp`, and
  `linkedin` replace older files; `facebook`, `twitter`, `telegram`, `icq`, and `signal` keep older
  exports alongside (`signal` writes the recovery key to `sources/signal/key.txt`, mode `0600`,
  never echoed or logged); `gmail` places the first account in `data/takeout/` and extra accounts
  in `sources/gmail-<n>/`, removing the target `.mbox` when replacing an existing account so
  `extract` re-extracts it.
- `intake.state(con)` derives the full assistant state (`none`, `received`, `imported`, `problem`,
  `ingest_interrupted`, `owner_emails`, `pending_me`, free disk space, and `first_run`) strictly
  from disk and SQLite so setup can be closed and resumed days later. `GET /api/meta` exposes
  `setup.first_run` so `app.js` opens `#/welcome` automatically on a fresh empty database.
- `POST /api/intake/build` runs one background job (with backup beforehand): `extrair` →
  `indexar` → `identificar` (when new mail is present, pruning internal Takeout `.zip` copies once
  the `.mbox` is extracted) → `FAST_CHAIN`, streaming byte and message progress from
  `extract.extract` and `ingest.ingest` (`multiprocessing` `spawn`-safe). `POST /api/intake/me`
  saves or confirms owner email addresses (`identity.pending_me`, `identity.curate_me`), and
  `GET /api/intake/ai` reports active and local Ollama readiness (`ollama.urlopen` bypassing
  system HTTP proxies, `ollama.env_host()` environment detection without pre-acceptance DNS or
  network probes, `pipeline.gpu_models()`, and stdlib physical RAM detection). `POST /api/intake/ai-host`
  records the user's explicit host choice (validating private-network addresses via
  `ollama.check_private` and remembering dismissed `OLLAMA_HOST` prompts in `meta`), and
  `POST /api/intake/ai-pull` downloads required models in `JOBS` by streaming Ollama's
  `POST /api/pull` progress.

**What's new** (`#/news`, `web/news_api.py`): people who appeared and conversations that
moved over a chosen window (`visita` — since `meta["news:last_seen"]`, defaulting to 30 days on
the first visit — or `7d`, `30d`, `90d`), restricted to real people (`kinds.PERSON_ONLY`).
Because `people` is rebuilt from scratch and merges can shift `uid`s, arrival dates are tracked
by stable identity in `identity_seen(identity_id, first_seen)` (populated at the end of source
imports and `contacts people`; on the first run over an existing database, pre-existing
identities enter with `first_seen = NULL` so the existing archive is never shown as newly
imported, and merging old identities never creates a new person). `GET /api/news` returns up to
50 rows per list (`people_offset`, `conv_offset`, `groups_offset`): `new_people` distinguishes
a first-ever conversation in the window (`proof = "conversa"`) from a newly imported contact
(`proof = "importacao"`, including old archives imported now without filling moved
conversations); `conversations` ranks active people by `closeness`, with per-channel counts,
last date, a long-silence badge (`silence_years >= 1`) when resuming after a year or more, and
active group chats folded separately in `groups`. `last_seen` never advances on `GET /api/news`
(reloading does not clear the screen) and advances only via `POST /api/news/seen` when leaving
the screen or clicking **Mark all as seen** (with **Undo**).

**Desktop app** (`desktop.py`, `desktop_smoke.py`, `web/desktop_api.py`, `packaging/`): the same
server and pages in a native window (the system's own web view, through pywebview), packed with
PyInstaller into installers for macOS and Windows. `desktop.py` chooses the user's data folder
and sets `CONTACTS_ROOT` before anything reads `paths`, opens one instance per folder (ports
47650–47659, `data/app.json`), and sends what the program prints to `logs/saudade.log`. The
`/api/desktop/*` routes (open a link in the user's own programs, save a file to Downloads,
bring the window forward) answer only while the app runs, never under `contacts web`.
`saudade --smoke` is a self-test the installers' build runs inside each packaged program. All
of it is described in [DESKTOP.md](DESKTOP.md).

**Rewind** (`#/rewind`, `rewind.py`, `web/rewind_api.py`): the user's life in people, year by
year, and today's date in earlier years. `rewind.py` only reads (no model, nothing logged,
printed or sent out) and returns person ids and numbers; `web/rewind_api.py` checks the
parameters and turns ids into display fields. The counting reads only `interaction_years`, a
slice of `interactions` (one year by `ts`, or one date through the month-day index) and
`closeness`. Two things read more: each "on this day" row also carries one line of that day's
conversation (the first chat text the other person wrote, or the mail subject), and who may be
named comes from the same exclusion rule as campaigns (`campaigns.excluded_people_codes`).
Three endpoints:
`GET /api/rewind/life` (one row per year from the first year with three people to the last
with anyone: people, new, back after two years of silence, messages, calls; and up to twelve
"era" lanes, the people who most often held one of the three first places of a year),
`GET /api/rewind/year?year=` (totals, messages by channel, the day grid, the busiest day and
the longest streak of days in a row with one person, the ten most present people with their
movement since the year before, arrivals, reunions, and people present in the three years
before and absent in this one) and
`GET /api/rewind/today?day=&tz=` (who the user exchanged messages with on this date in earlier
years, with one line of the conversation and a thread Messages opens, and "traditions").
**Places in a year** go by days with contact, in either direction, so a year whose sent mail
is missing still has its people; on equal days, people the user talked with both ways come
first, then the most messages. Messages and calls are counted apart everywhere: a person only
phoned in a year is listed with their calls, and a day of calls only is not part of "on this
day". **Traditions** are people who wrote around the date (three days on each side, on UTC
days) in at least three earlier seasons, the last no more than five years ago, and whose days
around the date are too many to be chance: with all their days of contact spread evenly over
the year, seeing that many inside the window must have a probability of at most 0.002 (a
Poisson tail, `rewind.TRADITION_CHANCE`). Three days around the date make a tradition for
someone with twelve days of contact in all and none for someone in touch every week, so on
most dates of most archives the section is empty and is not drawn. **Who counts:** only people in the ranking (a `closeness` row), so never the
user, an organisation, a list, a one-sided sender or a group chat. **Who is named:** people the
user left out (do not contact; blocked or muted under `blocked_as_do_not_contact`; former
partners under `exclude_past_romance`) count in every number but are named only when the
setting `rewind_show_kept_out` is on (default off), and never under missed people or
traditions, which read as suggestions; someone the user called a company is never named.
**Time:** years are UTC years, as `interactions.day`, the Profile timeline and the Messages
filters; "on this day" follows the user's clock: the page sends its local date and its offset
from UTC (`tz`, minutes east), and the server never guesses the date. A row opens Messages at
its moment with `#/messages?person=&thread=&at=<epoch>`: the reader loads the window around
`at` and scrolls to the first message from then on.

**Messages** (`#/messages`, `web/messages_api.py`, `text_index.py`): read-only conversation
browser across personal email and all messenger archives (`whatsapp`, `signal`, `telegram`,
`facebook`, `linkedin`, `twitter`, `instagram`, `icq`). `GET /api/messages/threads?fonte=&pessoa=&q=&de=&ate=&dir=&grupos=&voice=&page=&size=`
returns paginated conversations (up to 100 per page, ordered by the latest message matching the
filters) alongside per-source message counts (`facets`) computed with all non-source filters
applied. Personal email threads group by `gm_thrid` (falling back to normalized subject) using
the personal-mail criteria (`is_spam = 0`, `is_bulk = 0`, `is_draft = 0`; inbound to the user,
or sent by the user to at most 5 recipients), and text queries search `subject` and `body_new`
only (never raw quoted `body`). Text search uses an in-database FTS5 trigram index
(`chat_text_fts` over `chat_messages.text` and `email_text_fts` over personal
`messages.subject`/`body_new`, with `trigram remove_diacritics 1`, `content=''`, and
`contentless_delete=1` on SQLite ≥ 3.45), preserving substring and phrase matching while
ignoring case and diacritics (`"joao"` matches `"João"` and vice versa) across search,
snippets, and browser highlights, and also matches `voice_transcripts.folded` in SQL
(`instr(folded, ?) > 0`) joined through
`chat_media.sha256`; user queries are quoted as literal phrases so quotes, `*`,
`-`, `AND`, and `:` never trigger FTS syntax. Lightweight triggers on `chat_messages`,
`messages`, and `message_flags` log modified row IDs into `text_index_dirty`, and
`text_index.sync` updates the index incrementally after imports, `identify`, `recut_bodies`,
relay deliveries, and `contacts update` (building in chunked transactions so the write lock is
released every few tens of thousands of rows). Queries under 3 folded characters — or any run
where the index is absent, mid-build, dirty, or unsupported by SQLite — fall back transparently
to `LIKE`, so stale results are never returned. `GET /api/messages/thread?id=&limit=&before=&after=&around=&month=&q=&person=&all=`
returns up to 200 chronological messages for `chat:<id>` or `email:<key>` with `(ts, id)`
cursors, active months, and in-thread search match positions; each `voice` message carries
`seconds`, `has_file`, `sha256`, `ext`, `mime`, and `transcript`, rendering an inline
`<audio controls preload="none">` player (never autoplay, with a **Download audio** link when the
browser's `canPlayType` returns empty for that MIME type: a download, not a new tab, because the
desktop app has one window only; a quiet notice when the export omitted
the audio file, and any local transcript underneath). `GET /api/voice/<sha256>` streams stored
voice files with HTTP `Range` (`206 Partial Content`) only when `sha256` exists in the active
database's `chat_media` table, never using the request as a filesystem path. The **voice
filter** (`voice=1`, or `voice=audio` for voice messages whose file is kept; offered only when
`voice` in the list answer says the archive has any) lists the conversations that hold voice
messages, counted by them, with no email; in an open chat its hits are the voice messages, walked
like search hits, and a search text then looks in transcripts only. On **Sources**
(`GET /api/sources`), `voice.stats(con)` reports per-source voice message totals, files present,
hours, and a short source-specific hint whenever audio files are missing. Message and transcript
text is rendered in the browser exclusively via DOM `Text` and `<mark>` nodes (never `innerHTML`),
and never enters server or client logs. When filtered by `person`, email thread titles and participants in the
list and messages in the open email conversation (`person=<uid>`, unless `all=1`) restrict to
exchanges involving that person, reporting `hidden_other_people` with an inline reader toggle
to show the whole thread and return.

**Companies** (`#/companies`, `web/orgs_api.py`): `organizacao` entities, kept separate from
people with their own counts. `GET /api/companies?q=&sort=volume|last|name&page=` lists name,
domains, messages received and sent, active years, last contact, how many of your people work
there (matching non-webmail domain or card company), and why it was classified as a company
(`kind_by`). `GET /api/companies/<uid>` shows addresses and associated people. Actions: **It's a
person** (`POST /api/person/<uid>/kind` `{"kind": "pessoa"|"organizacao"|null}`, recording the
user's word and clearing any `nao_pessoa` role) and **Do not contact**. Campaigns never target
companies (see `docs/PRODUCT.md`).

**Places** (`#/places`, `places.py`, `web/places_api.py`, `views/places.js`): offline world map
of where real people in the archive are, drawn in SVG (Natural Earth I projection) from
`src/contacts/placedata/world_110m.json` with zero network requests. Countries are shaded by
person count and cities are drawn as area-proportional circles, alongside searchable country and
city tables, zoom/pan and region shortcuts, closeness and role filters, and always-visible
counts for known places, likely-only places, and people with no known place. By default it uses
the same `scope=known|all` rule and `people_list_everyone` preference as **People**, so every
click on a country, city, circle, or unknown/likely summary card opens `#/people` with matching
`country`, `city`, `place_sure`, and `scope` parameters (`people_query.place_filter_sql`).
`GET /api/places`, `GET /api/places/filters`, `GET /api/places/world`, and
`GET /api/places/suggest?q=` are read-only; `POST /api/person/<uid>/place` records or clears an
identity-anchored place override in `owner_place` (`mode = 'place'` or `'none'`, surviving
rebuilds, merges, and splits, and treated as a positive user mark by `kinds.owner_kept`). What
is stored always comes from the resolver: an undo resolves the text of the snapshot again and
never writes fields taken from the request. On screen the place and the gender show twice in a
profile, at the top (`headSaid` in `views/person.js`, also in the **People** side panel) and in
the **Facts** card, and each has its own button; both open the same editor, one at a time.

#### Circles (`contacts circles`)

The larger social worlds in the user's archive (a community, a university, a workplace, school
parents). A circle is a cluster of *sources* sharing the same people, discovered without an
LLM:

1. **Sources**: every group chat, mailing list, non-webmail organization domain (excluding ISP
   domains whose people never co-occur elsewhere), and company on contact cards defines a set
   of people. Excluded throughout: the user and non-person entities (`kinds.py`). Small email
   threads are not sources (they tended to bridge unrelated companies through shared lawyers or
   investors); `--threads` uses them only to test whether a domain belongs to one organization.
2. **Bottom-up agglomeration** (`circles.agglomerate`): repeatedly merge the two source
   clusters with highest cosine overlap (`|A∩B| / √(|A|·|B|) ≥ 0.25`) and at least 2 shared
   people (down-weighting people who appear in >10 sources). Cosine similarity prevents one
   huge audience group from gluing separate worlds together (a 10-person team inside a
   1,000-person group scores 0.10; two 30-person cohorts sharing 20 people score 0.67). Above
   300 members, a circle only absorbs clusters already mostly inside it (union ≤ 1.2× the
   larger side).
3. **Worlds and subcircles**: circles merge in a second pass at cosine ≥ 0.12 with at least 5
   shared people and no size cap. Any world containing two or more circles becomes a parent
   circle with **subcircles** (`circles.parent_key`), such as a company and its teams or a
   university and its mailing lists.
4. **Membership**: a person belongs to every circle containing one of their sources, weighted
   by the share of their source weights (`1/√size`, lower for domains and card companies)
   falling into that circle (`circle_members.weight`). They are a core member (`core = 1`)
   wherever `weight ≥ 0.3` as well as in their top circle (allowing multiple circles per
   person), and peripheral (`core = 0`, "Also in this circle's groups") elsewhere. Circles with
   fewer than `circle_min_members` (8) core members are dropped.
5. **Naming**: each circle records its top 15 representative sources, active years, and count
   of close contacts today. Its fallback name comes from the most representative source title
   (groups ahead of lists, groups where the user writes first; for subcircles, a source
   distinct from the parent). By default, `contacts circles` asks the local model for a short
   name from source titles alone — never from message bodies — only for circles whose titles
   changed; `--no-names` skips the LLM.

Circle keys (`circles.key`) stay stable across runs by inheriting the key of the previous
circle with highest member Jaccard overlap (≥ 0.5). Custom names and hidden flags live in
`circle_overrides`.

#### Relations between people (`contacts relations`)

While most modules place the user at the center, `relations.py` infers ties *between* other
people: spouses, family members, colleagues, business contacts, and friends.

1. **Candidate pairs**, restricted to people who co-occur (never all `N²` pairs): members of
   the same group chat (up to 60 people), participants on a personal email (up to 6
   recipients), people sharing an organization domain or card company (up to 150 people; up to
   1,000 only reinforces pairs found elsewhere; domains with 5+ people where <20% co-occur in
   groups or emails are treated as mail providers rather than companies), people sharing a
   phone, landline, or email (up to 3: household; up to 30: office), an address-book card
   mentioning the other person ("Roberto's wife" in name, nickname, company, or title; card
   notes stay private and are never scanned for third-party names), and rare shared surnames
   among people who talk with the user.
2. **Evidence cues** (`relations.pieces`), each assigning a small explicit probability to a
   relation type: shared surname (rarer weighs more), married surname pattern across different
   first-name genders, one name carrying the other's surname, family-named group chat and its
   size, small emails involving only the pair plus the user outside a shared work domain,
   overlapping years on a company domain, shared landline, address-book mention, and each
   person's roles toward the user (two members of the user's family are family to each other;
   two people who worked with the user and share threads are colleagues). Cues combine via
   noisy-OR: `p = 1 − Π(1 − pᵢ)`.
   Coarse types: `conjuge` (spouse/partner), `familia` (parents, children, siblings,
   relatives), `colega` (colleague), `negocios` (business), `amigos` (friends), and
   `mesmo_grupo` (co-membership only, capped below 0.45 so it never displays as a named
   relation, serving only as a weak graph edge).
3. **Learning from user answers:** every confirmed or rejected pair updates the empirical
   yes/no counts of each cue present on that pair, shifting the cue's weight across all pairs:
   `p' = (p·5 + yes) / (5 + yes + no)`.
4. **Optional local model pass** (`contacts relations-model`, or
   `contacts update --relations-model`): for uncertain pairs (`0.3 ≤ p < 0.8`) among people
   close to the user, asks `evaluate.noul` yes/no questions over shared group titles, rule
   reasons, and a few short group messages where both write. Cached by input hash; model
   answers supersede rule scores.

**Directed kinship vocabulary.** Beyond generic `familia`, `relations.KIN` defines directed
labels: `conjuge` (spouse), `pai` (father), `mae` (mother), `filho` (son), `filha` (daughter),
`irmao` (brother), `irma` (sister), `avo_m`/`avo_f` (grandfather/grandmother), `neto`/`neta`
(grandson/granddaughter), `tio`/`tia` (uncle/aunt), `sobrinho`/`sobrinha` (nephew/niece),
`primo`/`prima` (cousin), `sogro`/`sogra` (father-/mother-in-law), `genro`/`nora`
(son-/daughter-in-law), `cunhado`/`cunhada` (brother-/sister-in-law), `padrasto`/`madrasta`
(stepfather/stepmother), `enteado`/`enteada` (stepson/stepdaughter), `ex_conjuge` (ex-spouse),
`meio_irmao`/`meia_irma` (half-brother/half-sister), `irmao_criacao`/`irma_criacao`
(stepbrother/stepsister), and `parente` (other relative), plus gender-neutral display forms
("child", "sibling"). Each stored row records `holder`: `"Y is father of X"` stores `pai` with
`holder = Y`, displaying as `"father"` on X's profile and as `"son"`/`"daughter"`/`"child"` on
Y's profile according to X's first-name gender. Rules emit specific kinship only when supported
by data: an address-book card saying `"Roberto's daughter"`, two identical compound surnames
(siblings), or two of the user's own relatives named in the user's address book or notes
(`"Mom"`, `"Aunt Rosa"`, `"Younger sister"`, `"my sister-in-law"`, current partner) via
`relations.DERIVE`. Otherwise the pair stays `"likely family (which relative?)"` for **Review**.

**User kinship.** Under "Who they are to you" on Profile, enabling `family` or `partner`
exposes one-click kinship tags to the user (mother-in-law, half-brother, ex-spouse, …), stored
in `owner_relations` between the user (`is_me`) and that person via `actions.set_kin` and kept
consistent with roles (`family`, current `partner`, or past `partner`).

**Logical kinship deduction** (`relations.deduce`). Premises: user answers (`p = 1.0`),
address-book/note kinship to the user (`0.9`), and high-confidence guesses (`p ≥ 0.8`, scaled
by `0.8`); `"nenhuma"` ("no relation") blocks deduction on that pair. Fixed rules cover
in-laws (spouse's parents ↔ parents-in-law; unique spouse's parent-in-law → that spouse's
parent), full/half/step-siblings, grandparents, aunts/uncles (including by marriage), cousins,
siblings-in-law, and stepparents, while respecting divorced parents (`ex_conjuge`). Deductions
score `0.95 × premises` (`0.8` for likely siblings, `0.85` for aunt/uncle by marriage), are
stored in `person_relations` with source `dedução` and an explicit explanation, respect
uniqueness of biological parents and current spouse, and never overwrite a contradicting user
answer (surfacing the conflict alongside it instead). Deduction runs automatically after each
user answer, after `contacts relations`, and via the **Deduce kinship** button on Profile and
**Review** > **Relations**.

**Exclusivity from user answers** (never from guesses): someone with a confirmed spouse (or who
is the user's current partner) receives no other `"likely spouse"` guess; someone with a
confirmed father or mother receives no competing guess for that parent slot unless the user
marks more than one.

`person_relations` is recomputable; `owner_relations(ident_a, ident_b, relation, created_at,
holder)` is anchored to exclusive identities (`tags.own_anchor`) like `link_decisions` and
survives rebuilds (`nenhuma` hides the pair). Across merges and splits, identity-anchored
answers follow their identities (if a merge combines two different answers on the same pair,
the newer one wins with a notice; splitting restores each to its record). Effective relation:
user's word first, else model or rule (`"likely"` from `0.8`, `"maybe"` from `0.5`).

For graph views, `relations.edges(con, min_p=0.5)` returns person-to-person edges
`[(person_a, person_b, kind, p, weight)]` (`weight = p × TYPE_WEIGHT`, from `1.0` for spouse
down to `0.2` for `mesmo_grupo`), and `GET /api/relations/graph?min_p=&limit=` serves nodes and
edges by `uid`.

## Models

| Task | Default Ollama tag | Method |
|---|---|---|
| Company or person | `gemma4:26b-a4b-it-q8_0` | yes/no probability (`evaluate.noul`) |
| Roles and past/present | `qwen3.8:latest` | yes/no per role with evidence and user career context; newly added roles run incrementally without redoing existing ones |
| Same person? (duplicate judge) | `qwen3.8:latest` | yes/no over two mini-profiles |
| Topics and content↔person matching | `nomic-embed-text:latest` | embeddings (`clustering: ` prefix, 768 dims) + clustering; sampled units scored for substantive topic vs. small talk to flag noise clusters |
| Topic names, outreach drafts | `gemma4:26b-a4b-it-q8_0` | text generation from evidence snippets |
| Relationship stories: block reader & sentence verifier (`story_reader_model`) | `gemma4:26b-a4b-it-q8_0` | dated notes over ~24k-char blocks (`story_notes`) + per-sentence `evaluate.noul` verification |
| Relationship stories: prose writer (`story_writer_model`) | `gemma4:26b-a4b-it-q8_0` | multi-paragraph prose (80–450 words) from notes and structured profile sources; a larger model such as `muse-glimmer-1.5` writes fuller stories from the same notes, about five times slower |
| Correspondence & year sheets (`contacts sheets`) | `gemma4:26b-a4b-it-q8_0` | reuses `story_reader_model` dated block notes across contacts with `≥ sheets_min_messages` messages in a year + writes content-hashed annual summaries (`story_writer_model`) whose `[N1, N2...]` citations resolve to passages in code |
| Short circle names (`contacts circles`; `--no-names` skips) | `gemma4:26b-a4b-it-q8_0` | text generation from group, list, company, and domain titles only |
| Uncertain person-to-person relations (`contacts relations-model`) | `gemma4:26b-a4b-it-q8_0` | yes/no per relation type (`evaluate.noul`) on uncertain close pairs |
| Ask: semantic retrieval (pilot) | `embeddinggemma:300m` | dedicated vectors in `data/memoria.db`, with the prefixes the model was trained with (`memoria.VECTOR_PROMPTS`); other models can be built side by side (`contacts memory index --vectors`) |
| Ask: passage reading and cited answers (pilot) | `gemma4:26b-a4b-it-q8_0` | structured JSON loop over batches of 8 passages, up to 3 batches and 2 extra searches; cited passages decide there is an answer, and one yes/no question (`evaluate.noul`) says whether to read the next batch |
| Ask: query planner fallback (only when rules leave unused tokens or match no rule) | `gemma4:26b-a4b-it-q8_0` | schema-constrained JSON (`memoria.PLAN_SCHEMA`) seeing only the question, today's date, and filter menu; validated in code; 1–2 s |

Only one heavy GPU job runs at a time against the user's Ollama (`http://127.0.0.1:11434` by
default, or `settings.get("ollama_host")` after explicit user acceptance of a private-network
address; `OLLAMA_HOST` in the environment is surfaced as an opt-in prompt and never activates
remote calls on its own). Every Ollama request passes through `ollama.urlopen()`, which rewrites
the base URL via `ollama.at()` at call time and uses a dedicated `ProxyHandler({})` opener so
system HTTP proxies never intercept local or private-LAN calls. `ollama.check_private()` resolves
the host once per process execution and requires all resolved IPs to be non-global (`10/8`,
`172.16/12`, `192.168/16`, `127/8`, link-local, Tailscale `100.64/10`, IPv6 `::1` and `fc00::/7`);
public internet addresses, non-`http` schemes, and `:cloud` model tags are always rejected in
code. When a remote private host is active, each model step or job logs one row beforehand in
`outbound_log` (`provider = "ollama"`, step name and host address only, never names or message
content). `contacts update` verifies required Ollama models up front (including
both `story_reader_model` and `story_writer_model`) and prints the exact `ollama pull` commands
if any are missing. Local models that always produce a reasoning trace (`/api/show` lists
thinking levels such as `low`, `medium`, `high` without `false`) are detected once per process
and cached in memory (`ollama.py`), automatically receiving `think: "low"` with extra token
headroom while `evaluate.noul` reads logprobs at the first answer token after the reasoning
trace; empty model replies raise an error rather than returning `0.5` or an empty story.
Models that accept `think: false` receive the exact same request payload byte for byte.
Changing the embedding model clears vectors from the old space (`meta.embed_space`) and marks
topic clusters for refitting (`meta.topics_fit_space`); run `contacts embed` followed by
`contacts topics`.

Roles, reading and writing can each use a different model, and a computer may not hold all of them.
When Ollama answers 500 because one does not fit, `ollama.open_model` unloads the other models
Saudade uses (never one another program loaded) and tries once more.

## Update pipeline (`contacts update`)

Backup (`contacts backup`) → sources → people → match candidates → people → emails → embeddings
→ topics → duplicate judge → match candidates → people → match candidates → people (final) →
company vs. person (`contacts orgs --all`, uninspected contacts only) → circles → emails →
topics → estimated roles → person-to-person relations (rules, seconds) → LLM roles → stories →
sheets (`contacts fichas --minutos <sheets_budget_minutes>`, bounded time budget per update) →
(with `--relations-model` only) LLM relations on uncertain close pairs. Fast mode (`--no-gpu`)
stops after the rule-based steps, ending with unnamed circles; the full pipeline names changed
circles with the local model. If one source fails during import, its previous rows stay and the
pipeline continues (exiting non-zero at the end); if any later step fails, the pipeline stops
and prints the command to resume (`contacts update --no-import --no-backup --from N`).

## What is not recomputed

These tables hold user decisions and action history; no rebuild can recreate them.
`contacts backup` copies the entire SQLite database and exports these tables to JSON (writing
every identity as `(kind, value)` rather than database-local integer IDs) in `data/backups/`,
mode `0600`, keeping the last 3 backups. A second run on the same day overwrites that day's
files; UI-triggered updates (**Sources**, **Preferences**) export the small decisions JSON
before every click while keeping the day's first full `.db` copy intact.

| Table | Contents |
|---|---|
| `me` | Email addresses confirmed (or rejected) as belonging to the user |
| `me_identities` | Non-email identities claimed as belonging to the user ("This is me") |
| `identity_seen` | First-seen timestamp per identity (`NULL` for identities already present when tracking began) |
| `owner_identities` | Identities (currently email addresses) added by hand to a person, anchored to an existing identity |
| `link_decisions` | Same person / different people decisions |
| `profile_overrides` | User-assigned roles, primary relation, closeness override, and personal notes |
| `do_not_contact` | Do-not-contact marks |
| `campaigns`, `campaign_versions`, `campaign_people`, `campaign_identities`, `campaign_people_absorbed` | Campaigns, recipients, status, newsletter consent, and rows set aside during merges (restored on split) |
| `campaign_groups` | Suggested group chats per campaign, drafts, and sent/skipped status (keyed by stable `thread_key`) |
| `owner_feedback` | Right/wrong marks on profile facts, topics, and stories (keyed by item hash) |
| `system_feedback` | Free-text comments submitted via the **Comment** button |
| `contact_log` | Log of every sent outreach message |
| `person_registry`, `uid_alias`, `uid_former` | Stable person `uid`s used by URLs and campaigns |
| `outbound_log` | Audit log of every request that left the machine |
| `circle_overrides` | User-assigned circle names and hidden circles |
| `owner_relations` | User-confirmed relations between people (by identity, including `nenhuma`) |
| `owner_kind` | User-confirmed entity kind (`pessoa`, `organizacao`, `outro`) by identity |
| `owner_name` | User-chosen display name for a person, company, or the user (by exclusive identity; newest wins on merges, while `people.name_auto` keeps the computed source name) |
| `owner_gender` | User-confirmed person gender (`f`, `m`, or `none` to keep unidentified) by identity |
| `owner_place` | User-confirmed person place (free text and resolved country, region, city, and coordinates, or `mode = 'none'` to keep unknown) by identity |
| `owner_lists`, `owner_list_members`, `owner_list_addresses` | User-created lists, members and dismissed suggestions (by identity), and imported email addresses (normalized for matching, plus the address as written, the name its line carried, and whether the user set it aside) |
| `voice_transcripts` | Local voice-message transcriptions keyed by audio `sha256` (`text`, `folded`, `language`, `engine`, `model`, `seconds`, `created_ts`), preserved across source re-imports and backed up/restored in `OWNER_TABLES` (`backup.restore` backfills `folded` on legacy exports) |
| `ask_verdict` | User right/wrong verdicts (`ok` / `errado`), optional one-line expected answer, cited passage keys, and server-recorded answer on **Ask** questions (keyed by stable hash of normalized question, pinned person `uid`, and `groups` flag; backed up/restored in `OWNER_TABLES` and never copied into `memoria.db` or disguised demo archives) |

## Configuration

Personal rules live in configuration rather than hardcoded constants: every preference has a
sensible default and can be toggled or tuned per user. One module owns `data/config.json`:
`settings.py` (`settings.get(key)`, `settings.save({key: value})`). A missing file uses
defaults; an invalid value in the file falls back to its default and surfaces in
`settings.problems()` and in the UI. Saving validates every value up front (any error aborts
the write), preserves extra keys (`"me"`, API keys under `"online"`, etc.), and atomically
replaces the file with mode `0600`. `CONTACTS_CONFIG` overrides the file path (tests use an
isolated file; the demonstration base has preferences of its own, see below).

**Demonstration mode** (`demo_mode.py`, `shape.py`, `demo_shape.py`, `web/demo_api.py`,
`views/demo_card.js`). The program can be opened on two kinds of demonstration archive inside
`<home>/demo/` (built in `<home>/demo.building/` by a child process and swapped into place at
the end), restarting into that folder (`paths.activate_root`; the desktop app reopens with
`--demo`, and on Unix/macOS the terminal server replaces itself via `os.execve` on the same
port): (1) **sample data** (`demo.generate(..., showcase=True)`), available from the welcome
screen, Preferences, or `contacts web --demo`, which never reads the user's database; and (2)
**my data disguised** (`demo_mode.build_disguised`), available in Preferences once the active
database has at least 30 people with conversations. For disguised data, the child process opens
the active database (`paths.DB` / `paths.CONFIG`, honoring custom `CONTACTS_DB` and
`CONTACTS_CONFIG`) strictly read-only (`mode=ro`), runs aggregate queries (`shape.extract`)
that coarsen dates to `YYYY` or `YYYY-MM-01` and map people, companies, groups, and circles to
positional indices `0..N-1`, writes and re-reads `demo/shape.json` through the closed-set
firewall `shape.check` (bounded non-negative integers, booleans, ISO dates, and declared code
sets only), builds an in-memory salted `HMAC-SHA256` collision filter (`shape.build_avoid`, no
plaintext kept, including `owner_name.name`, `people.name_auto`, and free-text values in
`owner_place`, none of which ever cross into the disguised database; a place text that is
nothing but names of the program's own public tables of cities, regions and countries is public
geography and is left out of the filter and of the final check, `shape._public_place`), and **closes** the real database before calling `demo.generate_from_shape`
(zero model calls; caps of 1,500 detailed people and 400,000 messages with proportional scaling
and a UI notice when scaled; `voice_in` and `voice_out` activity codes produce invented `voice`
messages with invented durations, `sha256 = NULL`, and zero audio files copied into `demo/`). At the end it reopens the source database read-only strictly to
run `shape.leaks` across the raw bytes of every file in `demo.building/` (databases, `-wal`,
`-shm`, `memoria.db`, `config.json`, `shape.json`, photos, keys, logs) and across every value
of every table of its SQLite files (in the file, the columns of a row are stored side by side,
so a whole name next to another text column has no edge in the raw bytes): if any occurrence
of a real name, address, phone, handle, title, secret, audio `sha256` hash (`chat_media` /
`voice_transcripts`), or >=25-character sentence (including `voice_transcripts.text`,
`year_sheets.text`, date-stripped `story_notes` lines, and `ask_verdict` questions, answers, and
corrections, plus >=6-character words from `ask_verdict`) is found, or
a file cannot be read, `demo.building/` is deleted immediately and the previous `<home>/demo/`
stays untouched; the worker then draws the base again from another seed and checks it in full
(`demo_mode.DRAWS` attempts in all, each from an empty folder). The generated databases are compacted first (`VACUUM`, no pending journal),
so the values read are all the files hold. Where there is text, everything is looked for,
single words included; among bytes that are not text (database pages, packed numbers, search
indexes, pictures) only what cannot be spelled by accident counts: addresses, links, names of
two words or more, long sentences. Text of the program itself never counts
(`shape._program_strings`: the constants and names in the code of every module and the shipped
catalogs, read from the code, never from values held while running), nor do the source's own
table definitions. The generator's `avoid` reads the same list of names and handles as the
check, so it refuses beforehand what the check would find. Numbers get the same care: a row of
short numbers with no words is neither a sentence (`shape._SENTENCE_LETTERS`) nor a phone
(a comma separates numbers, and none has more than `shape._PHONE_MAX_DIGITS` digits), and
`demo_shape._free_second` moves a message to the next second when the ten digits of its time
read as a phone number of the source (a time is written as text in the keys of the search
passages).
Everything compared is folded the same way first (`shape._fold_utf8_lower`: lower case, and
every sign outside ASCII, read from the Unicode tables, turned into spaces of the same length),
so the edge of a word is the same next to "…" or an emoji as next to a comma, and a mark
written on a letter stays part of its word (`shape._is_word_char`).
The invented lists follow the language most people of the archive talk in (`person_language`),
and only without it the language in Preferences.
`python -m contacts.shape --db <path> [--out shape.json]` runs the read-only extraction from
the command line and prints aggregate counts only. `<home>/demo/` is a whole home of its own:
database, fresh preferences (no service keys, no personal exclusions, no `web_hosts` or
`ollama_host`), search index, and its own access key and `contatos_demo_<port>` cookie, so the
demo key never opens the real base and a server in demo mode never opens the real database or
reads its key. While demo mode is active, imports, campaign sends/exports, external lookups
(`enrich.http_fetch`, `deliverability.check_domains`, `article.read`), and network preferences
are refused, and every screen carries the mark ("sample data" or "your data disguised · names
and texts made up") with **Back to my data**; `GET /api/meta` reports `demo` as `false` or
`{active, kind, scaled, can_switch}`. A base kept elsewhere (`paths.OWN_BASE_NAMES`) is carried
through the switch and restored on the way back, and "Erase everything and start over" removes
`demo/` too.

The **Preferences** screen (`#/preferences`; `GET`/`POST /api/preferences` in
`web/settings_api.py`) shows each setting with its explanation, current value, default, and a
**reset to default** action, plus an **Apply changes** button when saved changes require
recomputing derived tables. Closeness thresholds, `circle_min_members`, and `academic_domains`
also take effect across CLI runs and after restarting `contacts web`.

**Your email addresses** has its own editor there (`views/own_addresses.js`; `GET`/`POST
/api/preferences/me`): one list of what the user typed (the `me` setting), what the system
found in sent mail or by name, and what the user marked on a person's page, each with where it
came from. The user adds several at once, says "it's mine" or "not mine", and each change is
written at once. An address taken away also leaves the typed list, which never ends up empty
(the last address of the user cannot go), and one typed by mistake that is in no message is
simply forgotten. Messages and people follow when the user applies it (`POST
/api/people/rebuild` with `identify`); the screen offers this while the list and the messages
disagree (`server._me_needs_identify`, which also sees an address the user said is not theirs).

| Key | Default | Description | Applies with |
|---|---|---|---|
| `me` | `[]` | You: Your email addresses. Addresses that belong to you; the system starts from these to find your others (Sent mail, same name). | `contacts identify` |
| `whatsapp_my_names` | `[]` | You: Your names in exported WhatsApp chats. Display names you appear under as a sender in `.txt` / `.zip` phone chat exports. | `contacts update` |
| `default_region` | `"BR"` | You: Country for your phone numbers. Two-letter code (`US`, `GB`, `BR`, `PT`, `IT`, …) used to parse numbers without a country prefix. | `contacts update` |
| `language` | `"pt"` | You: Your language. The language you write in. Drafts use each person's conversation language, falling back to this one. | next action |
| `shared_language` | `"en"` | You: Language for people who don't speak yours. Recipients who talk with you in another language get a piece's version in this language when available. | next action |
| `interface_language` | `"auto"` | You: Interface language (`auto`, `pt`, `en`; `auto` follows `language`). Controls screens, notices, terminal output, and model-generated summaries. | immediately |
| `data_languages` | `["pt", "en"]` | You: Languages in your archive (`pt`, `en`, `it`, `es`). Vocabulary enabled when parsing messages, headers, bounces, and kinship. | `contacts update` |
| `blocked_as_do_not_contact` | `true` | Who stays out of suggestions: Blocked and muted people count as "do not contact" (Twitter/X, Instagram, Signal, WhatsApp) — excluded from suggestions, groups, newsletter exports, and online lookups. | next action |
| `exclude_past_romance` | `true` | Who stays out of suggestions: Keep former partners (confirmed, likely, or uncertain model guesses) out of campaigns, groups, and online lookups unless added manually. | next action |
| `rewind_show_kept_out` | `false` | Who stays out of suggestions: Show people you left out in Rewind. Off: people marked "do not contact" and, following the two settings above, blocked people and former partners count in Rewind's numbers but are not shown by name. On: they appear in each year's story, and still never under "Missed" or "Around this time of year". | next action |
| `exclude_never_replied` | `true` | Who stays out of suggestions: Leave out people who received messages from you and never wrote back, unless you labeled their role or closeness. | next action |
| `show_photos` | `true` | Photos: Show local photos of people in place of initials across screens. | next action |
| `photo_sources` | `["agenda", "whatsapp", "linkedin", "twitter", "pasta"]` | Photos: Priority order when multiple local sources have a photo for the same person; uncheck a source to hide its photos. | next action |
| `campaign_channels` | all (`email`, `whatsapp`, `signal`, `telegram`, `linkedin`, `sms`) | Channels: Channels campaigns may suggest (SMS/iMessage is suggested only for close contacts with no other channel). | next action |
| `apps_left` | `[]` (from `whatsapp`, `signal`, `telegram`, `facebook`, `linkedin`, `twitter`, `instagram`) | Channels: Apps you no longer use. History still counts for closeness and stories, but never as a way to reach someone, campaign channel, or suggested group. | next action |
| `preferred_email_domains` | `[]` | Channels: Preferred email providers (`gmail.com`). An address there is the one "How to reach" shows, ahead of better evidence; one you confirmed still comes first, and a dead, full or abandoned mailbox never moves up. Campaigns keep choosing by evidence. | next action |
| `campaign_fatigue_days` | `30` | Campaign pace: Cooldown days between messages to the same person (family and very close contacts today excepted). | next action |
| `campaign_max_unanswered` | `2` | Campaign pace: Unanswered campaign sends before stopping (outside your closest contacts). | next action |
| `max_groups` | `3` | Campaign pace: Maximum suggested group chats per campaign (`0` disables groups). | next action |
| `group_fatigue_days` | `60` | Campaign pace: Cooldown days before suggesting the same group chat again. | next action |
| `twitter_bot_detection` | `true` | Bots and automation: Discount automated tweets and DMs written by apps on your behalf (repeated templates, mention bursts, automation services). | `contacts update` |
| `twitter_bot_sources` | `[]` | Bots and automation: Twitter/X app names (as listed by `contacts twitter`) that always count as bots. | `contacts update` |
| `twitter_human_sources` | `[]` | Bots and automation: Twitter/X app names that never count as bots (overrides false positives). | `contacts update` |
| `org_name_rules` | `true` | Companies, lists, and names: Recognize companies by business words in names ("Clinic", "Ltd", "Store") or service-desk prefixes (`contact@`, `sales@`) without calling the LLM. | `contacts orgs` |
| `org_name_words` | `[]` | Companies, lists, and names: Extra words in a contact's name that mark it as a company. | `contacts orgs` |
| `org_desk_addresses` | `[]` | Companies, lists, and names: Extra email local-part prefixes (before `@`) that denote a service desk rather than a person. | `contacts orgs` |
| `person_name_guard` | `true` | Companies, lists, and names: Protect personal names — common first + last names with no company word stay people even if work emails looked corporate to the model. | `contacts orgs` |
| `person_name_guard_min` | `8` | Companies, lists, and names: Minimum number of contacts sharing a first name for it to count as common. | `contacts orgs` |
| `estimate_gender` | `true` | Companies, lists, and names: Estimate each person's gender from their first name and messages. Off empties `person_gender` and hides the **People** filter and **Profile** line while keeping manual `owner_gender` corrections intact. | immediately (or `contacts people` / `contacts gender`) |
| `people_list_everyone` | `false` | Companies, lists, and names: In the people list, also show contacts who never exchanged direct messages with you (opening `#/people` on everyone by default instead of `scope=known`). | immediately |
| `mailing_list_domains` | `[]` | Companies, lists, and names: Extra domains that only host mailing lists and groups (added to built-ins like `googlegroups.com`). | `contacts identify` |
| `academic_domains` | `[]` | Companies, lists, and names: University domain prefixes (e.g., `"myuni."` for `myuni.edu`, alongside built-in `.edu`, `.ac`, and `"univ"`), so university contacts are not guessed as coworkers. | `contacts update` |
| `closeness_close` | `20` | Closeness and circles: Today's closeness threshold for "Close". | immediately |
| `closeness_present` | `8` | Closeness and circles: Today's closeness threshold for "Present" (must be below `closeness_close`). | immediately |
| `closeness_past_peak` | `12` | Closeness and circles: Peak closeness threshold for "Were close once" among people below "Present" today. | immediately |
| `closeness_half_life_months` | `12` | Closeness and circles: Months until a day of contact loses half its weight in today's closeness. | `contacts circles` |
| `closeness_silence_after_months` | `12` | Closeness and circles: Months without contact tolerated before today's closeness starts dropping faster. | `contacts circles` |
| `closeness_silence_half_months` | `6` | Closeness and circles: Months for today's closeness to halve during a long silence. | `contacts circles` |
| `closeness_one_way_out_pct` | `70` | Closeness and circles: Weight (%) of a day when only you wrote and the person did not write within `closeness_reply_days`. | `contacts circles` |
| `closeness_one_way_in_pct` | `25` | Closeness and circles: Weight (%) of a day when only the other person wrote and you did not reply within `closeness_reply_days`. | `contacts circles` |
| `closeness_reply_days` | `7` | Closeness and circles: Days before or after within which a message from the other side makes a one-sided day count in full. | `contacts circles` |
| `closeness_message_cap_words` | `100` | Closeness and circles: Maximum words counted per message (long messages weigh the same as medium ones). | `contacts circles` |
| `circle_min_members` | `8` | Closeness and circles: Minimum core members required to form a circle. | `contacts circles` |
| `ollama_host` | `""` | Local AI: Address of Ollama on another machine of yours on a private network (e.g., `http://my-server:11434`). Blank uses Ollama on this computer (`http://127.0.0.1:11434`). Public internet addresses and non-`http` URLs are rejected; remote steps log to `outbound_log`. | immediate (next model step) |
| `story_people` | `300` | Stories: Number of top-ranked people (today or peak) who receive a written relationship story (anyone who already has a story continues to be updated). | `contacts story` |
| `story_reader_model` | `"gemma4:26b-a4b-it-q8_0"` | Stories: Local Ollama model that reads correspondence blocks into dated notes and checks each written sentence (`:cloud` rejected). | `contacts story` |
| `story_writer_model` | `"gemma4:26b-a4b-it-q8_0"` | Stories: Local Ollama model that writes the relationship story from notes and profile cards (`:cloud` rejected). | `contacts story` |
| `story_auto` | `false` | Stories: At the end of `contacts update --no-gpu`, rewrite outdated stories and write missing ones if local Ollama responds (continuing without error when offline). | next fast update |
| `sheets_min_messages` | `20` | Stories: Minimum one-to-one messages exchanged in a single calendar year for a person to receive dated correspondence notes for **Ask**, starting from the closest contacts (`1`–`1000`). | `contacts sheets` |
| `sheets_budget_minutes` | `20` | Stories: Minutes each full `contacts update` may spend reading new correspondence blocks and annual sheets for **Ask** (`1`–`720`, never unlimited; remaining blocks resume on the next update). | `contacts update` |
| `model_requests_at_once` | `1` | Stories: How many correspondence blocks the sheets step reads at the same time (`1`–`4`). Worth raising only when Ollama runs with `OLLAMA_NUM_PARALLEL` above 1, which takes more memory. Notes, hashes and order stay the same. | `contacts sheets` |
| `voice_model` | `"auto"` | Voice: Local Whisper model to use for voice-message transcription (`"auto"` picks the best installed model on disk; Preferences narrows choices to installed models). | next transcription |
| `voice_auto` | `false` | Voice: At the end of every update (before refreshing **Ask**), transcribe newly arrived voice messages locally when the Whisper engine and a local model are present (continuing without error if unavailable). | next update |
| `online.dns` | `false` | Online lookups: Query DNS for email domain MX/A records (domains only, in batches), used by `contacts update --dns`. | `contacts emails --dns` |
| `online.gravatar` | `false` | Online lookups: Look up public Gravatar photo and profile by email hash. | `contacts enrich --provider gravatar` |
| `online.github` | `false` | Online lookups: Look up public GitHub profile by email or username. | `contacts enrich --provider github` |
| `online.website` | `false` | Online lookups: Fetch personal websites shared in email signatures, respecting `robots.txt`. | `contacts enrich --provider website` |

Any new personal rule that represents a user preference belongs in `settings.py`, never as a
hardcoded constant.

## Online enrichment (off by default)

`enrich.py` implements opt-in public data providers (Gravatar, GitHub, and personal websites
found in email signatures). Each provider runs only when explicitly enabled in
`data/config.json` (`"online": {"gravatar": true}`), and every outbound HTTP request (including
every redirect hop) is logged to `outbound_log(id, ts, provider, what, person_uid, status)`
before it leaves — `what` records only the data kind and a short reference, never raw personal
values. Fetched fields go into `person_enrichment(uid, provider, field, value, url,
fetched_at)` and surface as profile facts.
Never queried online: the user, anyone marked "do not contact", accounts blocked or muted in
any app, and past romantic relationships (`enrich.left_out`, using `tags.effective_roles`);
requesting one of these via `--uid` is refused with the reason. Outbound requests send an
honest bot `User-Agent` (`saudade`) without revealing why.
Email domain DNS checking (`contacts emails --dns`) follows the same gate: `"online": {"dns":
true}`, logging one row per batch of up to 250 domains (count only). Without it, deliverability
relies solely on local bounce messages and previously cached DNS results. `contacts update`
queries DNS only when `--dns` is passed; GitHub, Gravatar, and personal websites are queried
only via explicit `contacts enrich --provider <name>` runs, never automatically by the update
pipeline.

## Code conventions

- Importers never call `executescript` after deleting rows (`executescript` commits an implicit
  transaction mid-way); use `db.ddl` so an interrupted import rolls back cleanly.
- Each module creates its own tables (`CREATE TABLE IF NOT EXISTS`) without altering tables
  owned by other modules.
- CLI plugins expose `register(sub)` and `run(args)` and are listed in `cli.py` (`PLUGINS`).
- Shared modules distinguish command-line runs from web requests and background jobs via
  `surface.py` (`ContextVar` defaulting to `"terminal"`, set to `"screen"` around every HTTP
  request in `web/server.py` and inherited by `server.JOBS` workers): `surface.say(terminal=…,
  screen=…)` keeps CLI messages unchanged while pointing on-screen errors and notices at UI
  screens and steps. At the end of the first-run welcome build (`POST /api/intake/build`), the
  server also builds the Ask word search index (`memoria.index`, no model) on a best-effort
  basis so **Ask** works immediately without failing the build if indexing fails. After that
  the index follows the base: `contacts update` (and so a delivery from the relay) and the
  quick steps of **Sources** that rebuild people or messages end with `memoria.refresh`, which
  redoes only the passages that changed and never fails the update. Its vectors are brought up
  to date only on a run that may use the model, and only when the owner already turned the
  search by meaning on.
- Console output prints aggregate numbers only, except commands explicitly intended for the
  user (`--show`, `top`, `profile`, `tags`, `memory ask`).
- Tests never talk to a real Ollama: `tests/conftest.py` sets `CONTACTS_NO_REAL_OLLAMA`
  (`ollama.NO_REAL_ENV`), which every process the suite starts inherits, and `ollama.urlopen`
  then refuses, before the network, any request to an Ollama on its standard port that no
  test stood in for. A test that needs an answer brings its own (`ollama._open`, a patched
  `urlopen`, a pretend server on another port). So the suite gives the same result on a
  machine with models and on one without, and never loads the models of whoever runs it.
- Tests use synthetic data only (`tests/`). The generator of the synthetic archive lives in
  the program (`src/contacts/demo.py`; `tests/demo.py` is a thin wrapper kept for the tests
  and for `uv run python tests/demo.py`, and `--lang en` builds an English-language archive):
  the default profile is the fixed base the tests and screenshots use, and the showcase
  profile (`demo_showcase.py`) is the example data a person can open from the screen.
- Language-specific words matched by rules (quotes, footers, kinship, bounces, month names)
  live in `src/contacts/lexicon/` (one table per language), never inline in feature modules;
  internal prompt protocol markers (`EU`, `CONTATO`, `(assunto:`) live in `markers.py`. See
  `docs/I18N.md`.
