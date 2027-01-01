# Privacy policy

Saudade is software you run yourself. There is no Saudade service, company, or server that
receives your data. This page describes what the software does with your information, and it is
the privacy policy you can link to when you create your own Google OAuth client for the Gmail
relay.

## What Saudade reads

Saudade reads only the archives and apps you point it to: email exports, messaging apps,
social network exports, and, if you sign in with Google, your Gmail messages through the
read-only `gmail.readonly` permission. It never sends, changes, or deletes email.

## Where your data goes

- Everything is stored and processed on your own computer, or on a server you control.
- Nothing is sent to the authors of Saudade or to any third party.
- AI features run on your own Ollama: on this computer by default (`127.0.0.1:11434`), or on
  another machine of yours on a private network (such as your local network or Tailscale) only
  after you explicitly accept it on screen, with each step logged beforehand in `outbound_log`.
  Cloud models (`:cloud`) and public internet addresses are always refused.
- Voice-message transcription runs completely offline on your computer (`HF_HUB_OFFLINE=1`).
  If you choose to download a Whisper speech model from the screen, Saudade shows the public
  Hugging Face repository and download size beforehand, waits for your explicit click, logs the
  request beforehand in `outbound_log` (`provider = "whisper_model"`), and fetches the model
  files anonymously without any account token or personal data.
- Online lookups (DNS, Gravatar, GitHub, personal websites) are off by default. You can turn
  them on provider by provider, and every request is logged before it goes out.

## Your iPhone

**Preferences > iPhone** lets the Saudade app on your own iPhone show what this computer holds. It
is off until you turn it on. Then:

- The phone talks straight to this computer, on your home network or a private one of yours
  (Tailscale, a VPN). No server of anybody else is in between, and a caller from a public internet
  address is refused.
- The connection is encrypted with a certificate made on this computer. The phone learns it from the
  QR code on the screen and accepts no other.
- Each phone has its own key. This computer keeps only a hash of it, beside the database
  (`contacts.db.phone/`, readable by you only). **Remove** ends a phone's access at its next request;
  turning the switch off closes the door to all.
- The phone keeps no messages or people when the app closes, only its key, in the iPhone's Keychain.
- Whoever has the unlocked phone and passes its Face ID or passcode sees what you see. If you lose it,
  remove it here.
- The demonstration lets no phone in.

The technical side is in [IPHONE.md](IPHONE.md).

## Google user data

When you connect Gmail with your own Google OAuth client:

- Saudade asks only for read-only access (`https://www.googleapis.com/auth/gmail.readonly`).
- The sign-in token stays on your personal computer, in the system keychain. It is never sent to
  the server or anywhere else.
- New messages are copied only to your own server or computer, where they are added to your
  local database. They are not shared, sold, or used for advertising.
- Saudade's use of information received from Google APIs follows the
  [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
  including the Limited Use requirements.
- You can disconnect at any time with `mac_relay.py gmail-logout <address>`, or by removing
  access at <https://myaccount.google.com/permissions>. Deleting the `data/` folder removes
  everything Saudade stored.

## Demonstration mode

To show Saudade to other people without opening your real database, **Preferences ›
Demonstration** offers two separate demonstration databases, stored in a folder of their own
(`<home>/demo/`) with their own preferences, keyword search index, access key, and cookie:

1. **Sample data**: an invented archive built from fixed lists (`demo.py`, `demo_showcase.py`).
   Nothing from your own database or preferences is read.
2. **My data disguised**: an invented archive generated from the numerical and categorical
   shape of your database (`demo/shape.json`), which you can open and inspect at any time from
   the **See what was read from my data** button.

What **My data disguised** reads and what crosses into `demo/shape.json`:

- The builder opens your database **read-only** (`mode=ro`) in a separate child process, runs
  aggregate queries (`contacts.shape.extract`), writes `demo/shape.json`, and closes your
  database before generating the demonstration files. Your real database and preferences stay
  byte-for-byte unchanged.
- `shape.json` carries **only** bounded non-negative integers, booleans, dates coarsened to a
  year (`YYYY`) or to the first of a month (`YYYY-MM-01`), and words from small closed sets
  declared in code (language, region, channel, source, role, layer, and entity kind codes).
  People, companies, groups, and circles become positional indices (`0..N-1`), never database
  IDs or `uid`s. `contacts.shape.check` rejects free text, unknown keys, or out-of-range
  values at any depth before anything is generated.
- Personal rules and secrets never cross, even as numbers or codes: excluded contacts,
  blocked or "do not contact" lists, bot rules, review answers, comments, API keys,
  `ollama_host`, `web_hosts`, your interface language choice, and your own addresses are left
  behind; the demonstration folder starts with brand-new default preferences.
- To prevent an invented name, handle, phone, company, or title from matching someone in your
  real database by chance, the child process builds an in-memory set of salted cryptographic
  hashes (`HMAC-SHA256` with a fresh random 32-byte salt per run, never storing plaintext on
  disk or in logs) and draws another invented value whenever a candidate collides.
- Before the new demonstration folder replaces `<home>/demo/`, `contacts.shape.leaks` scans
  the raw bytes of **every** generated file (SQLite databases, `-wal`/`-shm`, search index,
  preferences, `shape.json`, photos, keys, logs) and, for the databases, every value stored in
  their tables, for full names, emails, phones, handles (`@`), companies,
  group/circle/list/campaign titles, preference secrets, voice audio `sha256` hashes
  (`chat_media` and `voice_transcripts`), and subjects or sentences of 25
  characters or more (including local voice transcriptions in `voice_transcripts`) from your
  source database. Invented voice messages in the disguised archive carry invented durations
  only (`sha256 = NULL`), and no audio files are ever copied into `<home>/demo/`. If even one
  occurrence is found, or a file
  cannot be read, the staging folder is deleted immediately and the previous demonstration
  folder is kept intact. The job then draws a whole new invented base and checks it again, up
  to three times; a draw that fails the check is never kept. A single everyday word does not
  count (a group called "Family" does not make the word "family" a leak, with or without a
  sign after it): only words written in the program's own code are let through, so an unusual
  one-word name, nickname or company is still checked. A phone number counts where it stands
  as a number, not as a row of digits inside a longer code of letters and digits. A row of
  short numbers with no words (years, ids in a list) is nobody's sentence and nobody's phone
  number: any base holds such rows, so they are not looked for. And since a time written as
  text is ten digits in a row, like a phone number, no invented message is given a second
  whose digits read as a phone number of yours. A word ends at any sign, in any alphabet: a
  name next to an ellipsis, a curly quote, a dash or an emoji is found just as it is next to
  a comma, and a mark written on a letter (a vowel sign, an accent typed apart) is part of
  the word. Inside data that
  is not text (pictures, search indexes, packed numbers), where a few bytes can spell a short
  word by chance, the check looks for what cannot appear by chance: addresses, links, names of
  two words or more and long sentences.
- The name of a city, region or country is public geography, not something of yours: an
  invented person may live in a city where someone you know lives. The invented places are
  drawn from a fixed list in the program and from the area codes of the invented phone
  numbers, never from your data, and who lives where never crosses (the shape carries no
  place, and your own corrections of a person's place stay behind). So a place text of your
  database that is nothing but names found in the program's own tables of cities, regions and
  countries ("Lisboa, Portugal") is not looked for. A place text with anything else in it (a
  street, a note, a town those tables do not hold) is forbidden like any other text.
- The invented people and texts are written in the language most of your conversations are
  in; that language crosses as a two-letter code.
- **What viewers can still see:** the overall shape is yours — anyone watching sees how many
  people exist, which years had the most contact, and which roles and circles exist; they just
  do not see who is who or what was said.
- **Isolation while running:** a server in demonstration mode never opens your real database
  or reads your real access key, uses a separate cookie name so switching back never leaks or
  overwrites keys, and turns off file imports, campaign sends/exports, external lookups, and
  remote network/model settings.

## Contact

Questions about this policy: open an issue in the project's GitHub repository.
