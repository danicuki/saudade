# Saudade Design System

Saudade is a private relationship map and correspondence secretary running locally on the user's machine. Its web interface is an **Operate** surface: people open it to review duplicates, understand decades of ties, check who drifted away, and reach out personally — never to be sold to, and never to let anything leave `127.0.0.1`.

Every screen must read first as a clear, dense working tool of its category. Visual identity enters strictly through **typography, palette, density, and one signature move** — never through novelty navigation, decorative illustrations, or non-standard controls.

---

## 1. Design Principles

1. **Operate tool, calm and dense.** Navigation stays predictable (left rail, standard links, sortable tables, standard buttons, chips, and tabs). Density serves scanning: numbers lead, prose stays under one short sentence or inside a collapsed *"How it works"* disclosure.
2. **One primary action per screen.** At most one `.btn.primary` leads any screen; secondary actions use neutral `.btn` or quiet `.btn.ghost`.
3. **Private by architecture and by sight.** Nothing loads from outside at runtime (`Content-Security-Policy: default-src 'none'; ... font-src 'self'`). Fonts, SVG icons, and charts (`static/charts.js`) are bundled locally.
4. **Resolved items update in place.** Decisions save immediately, update or remove the row without reloading or losing scroll/filter state, and offer **Undo** in `#toast`.
5. **Empty sections hide.** Cards without content are omitted rather than rendered as empty placeholders.
6. **Responsive down to 390 px.** Zero horizontal scroll on phone viewports; interactive controls meet WCAG 2.5.8 (`>= 24×24 px` hit area with spacing).

---

## 2. Signature Move: Relationship Temperature

*Saudade* means feeling the presence of someone across time and distance. Instead of generic status badges or arbitrary dashboard colors, every expression of closeness uses **one five-step thermal scale** derived from `closeness.CIRCLES`:

| Step (`circle`) | Meaning | Light solid / ink / bg | Dark solid / ink / bg |
|---|---|---|---|
| `proximos` (*Close today*) | Very present in daily life (`today >= close`) | `#c44725` / `#933015` / `#fbe7e0` | `#e87652` / `#f7a58b` / `#382019` |
| `presentes` (*Present*) | Regular, warm contact (`today >= present`) | `#ad6808` / `#824f05` / `#faefd9` | `#e5a63e` / `#f3c474` / `#332814` |
| `passado` (*Cooled off*) | Once close (`peak >= past_peak`), quiet today | `#35727c` / `#215963` / `#e1eff1` | `#5daab5` / `#8bd0da` / `#182c30` |
| `distantes` (*Distant*) | Light contact over the years | `#5c6c87` / `#46546b` / `#e8ecf2` | `#8797b3` / `#b3c0d6` / `#1e242e` |
| `fora` (*No closeness*) | Saved card / one-way / group-only | `#968d83` / `#635b52` / `#ece7e0` | `#6e6760` / `#a8a097` / `#292522` |

All `-ink` tokens pass **WCAG AA (`>= 4.5:1`)** against both their `-bg` pill fill and `--surface` in light and dark themes. Temperature is never communicated by color alone: every chip, legend, bar, and ring pairs with a text label, numeric score, or radial position.

### Where Temperature Appears
- **Closeness filter pills & chips** (`People` closeness bar, `Profile` header, `Review` merged cards).
- **"Today" closeness meters** in `People` and `Circles` member tables (`tempBar()`).
- **Concentric bands and ring legend on `Map`** (`--map-proximos` through `--map-distantes`, radiating from a warm center outward to cool slate).
- **Presence counts on `Circles`** (`n_close` and `n_present` indicators on circle cards and circle detail).
- **Closeness summary strip and reconnection cards on `Home`**.

### Avatar Ring Decision: Temperature, Not Role
Every avatar ring (`.avatar .ring`) encodes **Relationship Temperature** rather than the person's main role:
1. **Complete coverage from day one.** Closeness is computed deterministically from raw timestamps (`closeness.py`) without waiting for a local LLM run. When rings showed roles, over 60% of people — including very close contacts not yet tagged — displayed dead grey rings, and screens without role payloads (`Review` pairs, `Outreach` rows) fell back to grey as well.
2. **No redundant or competing color down table columns.** Wherever roles matter (`People` rows, `Profile` header), explicit labeled role chips (`● family`, `● partner`) already sit next to the name. Giving avatars the 5-step temperature ring removes an 11-color rainbow from column 1 while letting face piles on `Circles`, pair cards on `Review`, and lists show at a glance who is warm today vs. cooled off.
3. **Clear separation of color jobs.** Roles keep their categorical tokens (`--r-*`) on role chips and `Map` angular sectors; channels keep `--c-*` on stacked timelines; operational states keep `--good`/`--warn`/`--bad`.

---

## 3. Palette Tokens (Light & Dark)

Both themes are deliberately composed around archival paper, warm umber ink, and evening dusk — avoiding sterile white-and-slate defaults, neon cyan, and violet/lavender accents.

### Shell & Surface Tokens

| Token | Light (*Warm Linen*) | Dark (*Evening Dusk*) | Purpose |
|---|---|---|---|
| `--bg` | `#f5f0e8` | `#171514` | Main page canvas |
| `--rail-bg` | `#ebe4d8` | `#121316` | Left navigation rail |
| `--rail-border` | `#dcd3c4` | `#262528` | Rail divider hairline |
| `--rail-hover` | `#e1d8c9` | `#1c1d21` | Rail link hover fill |
| `--surface` | `#fcfaf6` | `#201d1b` | Cards, tables, inputs, dialogs |
| `--surface-2` | `#efe9df` | `#292522` | Subtle recessed fills, hover rows, code/cite blocks |
| `--surface-3` | `#e4dccf` | `#332e2a` | Meter tracks, neutral pills, avatar fallbacks |
| `--border` | `#e1d9cb` | `#322d29` | Card borders and table row hairlines |
| `--border-strong` | `#c9bfb0` | `#463f3a` | Button, input, and chip outlines |

### Ink, Action, and State Tokens

| Token | Light | Dark | Contrast on `--surface` | Purpose |
|---|---|---|---|---|
| `--text` | `#1f1b18` | `#f3ede5` | `16.4:1` / `14.4:1` | Primary ink |
| `--text-2` | `#524a42` | `#c6bdb2` | `8.3:1` / `9.0:1` | Secondary copy, labels, nav items |
| `--muted` | `#6c6359` | `#988f84` | `5.5:1` / `5.3:1` | Metadata, hints, axes (AA even at 11–12 px) |
| `--accent` | `#a64023` | `#e27c58` | `6.0:1` / `5.8:1` | Primary CTA, active nav/tab, links |
| `--accent-hover` | `#8c341b` | `#ec8f6e` | — | Primary CTA hover |
| `--accent-ink` | `#fffaf6` | `#19100c` | `6.0:1` / `6.5:1` on `--accent` | Text on filled primary buttons |
| `--accent-weak` | `#f7e5dd` | `#38221b` | — | Selected row / active nav tint |
| `--focus` | `#2563eb` | `#6ba6ff` | `> 4.5:1` | `:focus-visible` keyboard ring |
| `--good` / `--good-bg` | `#1c7436` / `#e3f3e7` | `#5cc97a` / `#162d1d` | `5.1:1` / `7.1:1` | Active email, verified fact, completed job |
| `--ok` | `#216b62` | `#66bfb2` | `5.9:1` / `7.7:1` | Valid email, secondary positive status |
| `--warn` / `--warn-bg` | `#8f5b00` / `#faeed4` | `#e6ab3f` / `#332711` | `5.0:1` / `7.1:1` | Stale email, pending step, model doubt |
| `--bad` / `--bad-bg` | `#b32f28` / `#fae4e2` | `#f27872` / `#381b1a` | `5.2:1` / `5.8:1` | Dead email, do-not-contact flag, errors |

State colors appear **only** when communicating real operational meaning — never as decorative card accents.

---

## 4. Typography

Two open-licensed (**SIL Open Font License 1.1**) variable font families are bundled under `src/contacts/web/static/fonts/` with their `OFL.txt` licenses (`142 KB` combined `.woff2`, full Latin + Latin Extended for Portuguese, English, Italian, and Spanish diacritics, loaded strictly from `'self'`):

1. **`Plus Jakarta Sans`** (`PlusJakartaSans-Variable.woff2`, 59 KB, weights `200–800`) — `--font-sans`. Humanist-geometric UI face with open apertures and native OpenType tabular numerals (`tnum`) for dense tables, controls, chips, and charts.
2. **`Lora`** (`Lora-Variable.woff2`, 83 KB, weights `400–700`) — `--font-serif`. Brushed literary serif reserved for human names and correspondence: the `Saudade` wordmark, `h1` page and person titles, relationship stories (`.story`), and cited archive answers (`.answer`).
3. **System monospace** (`--font-mono`: `ui-monospace, "SF Mono", Menlo, Consolas, monospace`) for raw addresses, domains, and keyboard shortcut caps (`.kbd`).

### Type Scale

| Role | Family | Size / Line-height | Weight | Features |
|---|---|---|---|---|
| Profile / Circle `h1` | `--font-serif` | `26px / 1.2` (`20px` on phone) | `600` | `-0.015em`, `text-wrap: balance` |
| Page `h1` | `--font-serif` | `24px / 1.2` | `600` | `-0.015em`, `text-wrap: balance` |
| Headline stat (`.value`, `.figures .v`) | `--font-sans` | `20px–26px / 1.2` | `600` | `tabular-nums`, `-0.02em` |
| Story & Ask prose (`.story`, `.answer`) | `--font-serif` | `15.5px / 1.65` | `400` | `max-width: 68ch`, `text-wrap: pretty` |
| Card `h2` | `--font-sans` | `15px / 1.3` | `600` | `-0.01em` |
| Body & controls | `--font-sans` | `14px / 1.45` | `400–500` | — |
| Data tables (`table.data`) | `--font-sans` | `13.5px / 1.4` | `400–500` | `tabular-nums` on numeric & age columns |
| Secondary meta (`.small`, `.chip`, `th`) | `--font-sans` | `12px / 1.35` | `500` | `tabular-nums` on counts/percentages |
| Eyebrow / group label (`.section-title`) | `--font-sans` | `11.5px / 1.2` | `600` | `uppercase`, `+0.04em` tracking |

---

## 5. Spacing & Radius Scale

- **Spacing (4 px base):** `--sp-1: 4px`, `--sp-2: 8px`, `--sp-3: 12px`, `--sp-4: 16px`, `--sp-5: 20px`, `--sp-6: 24px`, `--sp-8: 32px`.
  - Page sections stack with `20px` gap (`.page`); cards pad `16px 18px` (`12px 14px` on `<= 640px`); sibling chip groups use `4px–6px` gap.
- **Radius:**
  - `--radius-xs: 4px` (focus rings, `.kbd`, `.src` source tags)
  - `--radius-sm: 6px` (small buttons `.btn.sm`, channel badges `.ch`, `.fb` buttons)
  - `--radius-md: 8px` (standard `.btn`, inputs, selects, nav items, `#toast`, tooltips, `.view-chip`)
  - `--radius: 10px` (cards, dialogs, modals)
  - `--radius-pill: 9999px` (closeness & role pills, avatars)

---

## 6. Brand Mark

The inline Saudade mark (`.brand-mark` in `index.html` and `/static/icon.svg`) depicts a warm central core (`--t-proximos`), an inner amber ring (`--t-presentes`), and an open outer dusk orbit (`--t-passado`) holding a companion dot at a distance — two people connected across years.

---

## 7. Core Components

- **Buttons (`.btn`, `.btn.primary`, `.btn.ghost`, `.btn.sm`):** `32px` standard height (`26px` `.sm`, minimum `24×24 px` hit box for icon controls). One `.btn.primary` per view.
- **Filter bars & chips (`.saved-views`, `.filter-chips`, `.chip`, `.temp-chip`):** Distinct filter dimensions always carry a `.filter-group-label` and visual separation (squared `.view-chip` slices vs. pill `.filter-chip` closeness filters).
- **Tables (`table.data` inside `.card.flush > .table-wrap`):** Sticky headers, tabular numerals, `white-space: nowrap` on relative dates (`td.col-last`), hover/focus quick row actions (`.row-actions`), `Shift+click` batch bar (`.batch-bar`), and right-hand dossier drawer (`drawer.js`) preserving scroll and filter state.
- **Cards (`.card`, `details.how-it-works`):** Flat warm surface with `1px solid var(--border)` and subtle ambient shadow. Long explanations fold into `details.how-it-works`.
- **Tabs & Segmented Controls (`.tabs`, `.seg`):** Bottom-bordered `.tabs` with active `--accent` indicator and tabular `.count`; compact `.seg` tri-state toggles (`no / now / past`) for role confirmation.
- **Toasts (`#toast`):** Bottom-centered floating confirmation (`role="status"`), staying `9 s` when offering an inline **Undo** button.
- **Charts (`static/charts.js`):** Hand-crafted inline SVG (`yearsChart`, `circleYearsChart`) and HTML5 Canvas (`map.js`, `ties.js`) reading CSS tokens via `cssVar()`, with exact-number hover tooltips and collision-free axis ticks at all widths.

---

## 8. States & Accessibility

- **Empty (`.empty`):** Centered concise explanation with a direct local action button where applicable (`calcNowCard`), or completely omitted when a card is optional on a profile or dashboard.
- **Loading (`.loading`, `.jobbar`):** Non-blocking inline progress bar with step counts (`done / total`) and reduced-motion-safe `.spin` indicator; users can navigate between screens while a local background job finishes.
- **Error (`.error-box`, `#toast.bad`):** Plain-language cause and recovery action; form text is never wiped on a failed save.
- **Selected & Focus (`.row-selected`, `.drawer-active`, `:focus-visible`):** `2px solid var(--focus)` keyboard focus ring on every interactive element; `--accent-weak` row highlight when selected or open in the drawer.
- **Motion (`prefers-reduced-motion: reduce`):** Disables continuous spinner rotation and toast slide translation while preserving opacity and color state transitions.
