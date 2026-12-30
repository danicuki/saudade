# How to test, validate, and give feedback

The system only suggests and prepares: nothing is ever sent without you. Every correction you
make is saved by identity, survives every rebuild, and every `contacts update` starts with a
backup (`data/backups/`).

## 1. Open the interface

- On the machine running Saudade: `uv run contacts web`. From another computer, use
  the SSH tunnel described in `README.md`. The access key is stored in
  `data/contacts.db.web.key` and stays the same across server restarts.
- To explore safely on example data first, click **Preferences › Demonstration › Open with
  example data** (or run `uv run contacts web --demo`). Nothing you do there touches your real
  database, and **Back to my data** returns to it.
- In **Preferences** (saved in `data/config.json`), review and toggle personal rules: keeping
  former partners out of suggestions, treating blocked accounts as "do not contact", campaign
  channels, apps you no longer use, and online lookups.

## 2. Automated tests

`uv run --no-sync pytest -q tests/` runs the full suite on synthetic data only (browser tests
require headless Chromium). If anything fails, note the summary line at the end.

## 3. Validate against what you know (first session, about 1 hour)

For each step: what to check, what should appear, and how to fix mistakes. Fixing mistakes
also teaches the system: role answers train the fast classifier, and merges and splits persist
across rebuilds.

1. **Closeness (5 min).** **Home** and **Map**: "Close today" and "Cooled off".
   Is someone very close missing? Is a company, mailing list, or bot mixed in? → on their
   profile, mark **Company** or **Neither person nor company** under "What it is"; a missing
   person is usually split across two records (step 3).
2. **Ten profiles you know well (20 min):** family, a business partner, friends, former
   colleagues, a service provider. On each **Profile**:
   - *Identities*: all of their emails and phone numbers, and none belonging to someone else
     → **Split**;
   - *Roles*: edit under "Who they are to you" (`now` or `past`; `no` is also an answer).
     Tags marked "likely" are estimates — confirm or clear them;
   - *Our story*: anything invented or misdated? → mark **wrong** on the story;
   - *Facts* and *Topics*: mark **right** or **wrong** on each item;
   - *How to reach*: does the top channel work today?
   - *Circles*: are they in the right circles?
3. **Same person (10 min).** Think of people who changed surnames, people saved under a
   nickname ("Mom", "Boss"), and people with separate work and personal emails. Search both
   forms in **People**; if they are two records, click **Merge with…** on the profile (search
   shows sources, contacts, and date ranges for each record).
   Then open **Review** → **Same person?** and decide around 20 pairs (`S`, `D`, or skip).
   Each side shows shared groups, mailing lists, and latest messages so you can tell who is
   who. People closest to you appear first; pairs the calibrated model thinks are different
   sit at the end. **In bulk** lists the most likely pairs at once: all start as "same
   person"; flip the wrong ones to **Different** (or **Skip**) and save the page. Decisions are saved immediately; to rebuild people right away, click
   **Apply my decisions now** at the top of the screen (shows how many decisions are waiting;
   takes about 1 minute) or run `uv run contacts update`.
4. **Uncertain roles (10 min).** **Review** → **Uncertain roles**: the people whose answers
   teach the classifier the most. Prioritize family and partners first: former partners stay
   out of campaigns only when the system knows.
5. **Circles (5 min).** **Circles** screen: the larger groups of your life (communities,
   university, companies, school). Rename them, hide ones that are not useful, and check
   whether any circle merges two unrelated groups.
6. **Emails (5 min).** On the profiles of 5 people who changed email addresses, the old
   address should show `stale` or `dead` and the current one `active`.
7. **Messages and voice notes (5 min).** On **Messages**, filter by a messenger source or search
   for a phrase, open a thread with voice notes to check inline audio playback (or the notice
   when an export omitted media), and check per-source voice message and audio file counts on
   **Sources**.
8. **Topics and content matching (5 min).** Run `uv run contacts topics --show` (local only)
   and, with an article of yours saved in a file,
   `uv run contacts topics --match @article.txt -n 30`: out of those 30 people, how many would
   you actually send that piece to?
9. **Dry-run campaign, without sending (10 min).** **Outreach** → **New campaign** (for
   example, a newsletter invite with a version in a second language). Check the bands, the
   **Left out** list and its reasons, and the language of each draft. Test consent on one
   person: **Accepted newsletter** → export (only that email appears) → **Withdraw consent** →
   export (empty). Delete or leave the test campaign unsent when done.

## 4. How to give feedback

- **Directly on the screen where you see an error.** Roles, notes, "Do not contact", company
  or bot classification, split, merge, same/different person, and right/wrong marks on facts,
  topics, and stories. This is the highest-value feedback: the system uses it right away and
  on every future run.
- **Comment button** (on every screen): note a bug, idea, wrong datum, or anything else. The
  note stays on your machine and is sent to nobody. Read your comments again on **Review** >
  **Quality**, where you can copy them (to paste into an issue or a message), mark them as
  resolved or erase them; `uv run contacts feedback` lists them in the terminal.
- **When filing an issue** (for example, on GitHub): name the screen, what you expected, and
  what happened. Screenshots help as long as they contain no real names, addresses, or
  messages (use `--demo` to reproduce); a person's `uid` (`#/p/<uid>`) is only meaningful on
  your own database.

## 5. Measure quality

- **Review** → **Quality**: counts of right/wrong marks by area and your saved decisions.
- `uv run contacts feedback --stats`: the same aggregate counts in the terminal.
- After your first session, these marks measure accuracy per area (merges, roles, stories,
  facts, topics) and show where improvements matter most.
