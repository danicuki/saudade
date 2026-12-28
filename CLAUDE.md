# Saudade — contributor guide

A private map of the people in someone's life, built from years of email, messaging apps, and
social network archives. Everything runs locally on the user's machine. Architecture lives in
`docs/ARCHITECTURE.md`, product design in `docs/PRODUCT.md`, and validation steps in
`docs/VALIDATE.md`.

## Principles for all code

1. **Generic, for anyone.** This repository is open source. Nothing in the code, tests, demo
   data, or documentation may name or describe a real user, real people, real companies,
   institutions, dates, or archive counts. Tests and demo fixtures use clearly invented names,
   addresses, and numbers (`.example`).
2. **Personal rules become configuration.** Any personal preference (retiring an app,
   discounting a follower bot, treating blocked accounts as "do not contact", keeping former
   partners out of suggestions, enabling an online lookup) must be a generic setting with a
   sensible default in `data/config.json` (and on the **Preferences** screen). Code never
   hardcodes life choices.
3. **Privacy and sovereignty.** Nothing leaves the machine unless the user enables it,
   provider by provider, and every outbound request is logged beforehand (`outbound_log`).
   Models run on the user's own Ollama: on this computer by default; on another machine of
   theirs over a private network only after explicit acceptance on screen (`ollama_host`).
   `:cloud` model tags and public internet addresses are always rejected. Logs and default CLI
   commands print aggregate counts only, never names or message content, except explicit
   user-facing display commands (`--show`, `top`, `profile`, `memory ask`).
4. **The user's word is final.** User decisions (same or different person, split, merge,
   roles, relations, confirmed email, do not contact) are stored by identity, survive every
   rebuild, and override any rule or model. They also train the classifiers and rules.
5. **Everything else is recomputable.** Importers, people, closeness, topics, roles, circles,
   and stories can all be rebuilt from raw sources; local-model jobs are incremental by input
   hash.

## Conventions

- Run `uv run --no-sync pytest -q tests/` before finishing; every new behavior gets a test.
- Documentation, code comments, docstrings, and commit messages are written in plain, simple
  English.
- Use `db.ddl` inside transactions — never call `executescript` after deleting rows.
- Roles follow one rule only: `tags.effective_roles`. Closeness follows one rule only:
  `closeness.CIRCLES`.
- **Languages** (`docs/I18N.md`): all user-facing text goes through `t()`/`tn()` (Python:
  `contacts.i18n`; JavaScript: `lib.js`), written as whole sentences with named parameters
  (`t("Gravado: {label}", label=x)`, never concatenated fragments), using the literal
  Portuguese text as the `msgid` key (unchanged mechanism). Both `pt` (identity) and `en`
  (`src/contacts/locales/en/<area>.json`) catalogs must stay complete; `tests/test_i18n.py`
  verifies this. Server and UI exchange codes (or structured messages `{"k", "a"}`); the UI
  never branches by comparing translated text. Nothing is translated at module import time:
  label tables store `N_("…")` and translate when rendered. Portuguese model prompts stay
  byte-for-byte identical.

## Working in parallel (git and worktrees)

- `main` is the stable branch. Build each feature on its own branch, preferably in its own
  worktree (`git worktree add ../email-history-<feature> -b <feature>`), and get review before
  merging.
- A fresh worktree has no `.venv` and no `data/`: run `uv sync --offline` and then
  `uv run --no-sync pytest -q tests/`. Tests use synthetic data only.
- Real data (`data/`, `sources/`) exists only in the primary working copy and is gitignored.
  Never read or write it from a worktree, and never put real names, emails, or messages in
  output, commits, or tests.
- Keep commits small, with the test suite passing, and write commit messages in English stating
  what changes for the user.
- **Task tracking:** `docs/BACKLOG.md` is organized into workstreams that touch disjoint files.
  Pick up a whole workstream (one worktree per stream), never an item from a stream another
  agent is working on. Remove completed items from `docs/BACKLOG.md` on the same branch. Do
  not start items listed under "Waiting on product decision" or "Parked ideas". Add newly
  discovered work to the appropriate stream in `docs/BACKLOG.md`.
- **Changed a screen?** Read `docs/DESIGN.md`, capture before/after screenshots with
  `tools/screens.py` (uses an isolated synthetic demo database at 1280 and 390 px), and follow
  the "Screen principles" in `docs/BACKLOG.md`.
- **After merge:** merge into `main` with `git merge --no-ff`, run the test suite on `main`,
  verify the worktree has no uncommitted changes, and remove both the worktree
  (`git worktree remove`) and the branch (`git branch -d`).
