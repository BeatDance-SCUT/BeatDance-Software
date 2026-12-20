---
version: alpha
name: Onyx Chapters
description: "A true-black iOS style with no accent hue: white is the accent. One raised charcoal tone holds content, controls are a family of heavy round discs and rounded-square keys, type is one grotesk set Heavy, and progress is a thin white line cut into the item's parts. Colour arrives only with content — flat saturated 16:9 posters and one card flooded with its item's own hue."
colors:
  page: "#000000"
  sheet: "#17171A"
  key: "#2E2E31"
  lift: "#3D3C41"
  ink: "#FFFFFF"
  ink-2: "#B8B7BC"
  ink-3: "#77767B"
  on-white: "#000000"
  scrim-badge: "rgba(0,0,0,0.72)"
  scrim-control: "rgba(0,0,0,0.30)"
typography:
  hero-figure: { fontFamily: SF Pro, fontSize: 64px, fontWeight: 800, lineHeight: 1.0 }
  page-title: { fontFamily: SF Pro, fontSize: 32px, fontWeight: 800, lineHeight: 1.15 }
  caps-label: { fontFamily: SF Pro, fontSize: 10.5px, fontWeight: 700, letterSpacing: 0.7px }
rounded:
  badge: 5px
  thumb: 10px
  key: 13px
  row: 19px
  tile: 22px
  stage: 24px
  card: 30px
  full: 9999px
spacing:
  surface-inset: 12px
  text-margin: 20px
  rail-height: 4px
  rail-gap: 4px
---

# Design System: Onyx Chapters (iOS)

All dimensions are iOS points on a 393–440pt-wide phone. This file describes a *style*: the reference app happens to queue long items made of named parts, but every example below is only an example — carry the treatment to whatever the product is.

## 1. Visual Theme & Atmosphere

Onyx Chapters is a black instrument panel. The page is true black (`#000000`) from the status bar to the home indicator, and almost everything on it is either white or a shade of charcoal. There is no accent hue anywhere in the chrome — no blue links, no green success, no orange badge. **White is the accent**: the one big round action button is a white disc with a black glyph, the reached part of a progress line is white, today's bar in a chart is white, a "done" check is a white disc. Everything that is not the point is charcoal.

Content sits on exactly one raised tone, `#17171A` — a barely-lifted sheet used for the thing that is *current* (the row you are on, the pinned "now" bar, a stat tile, a slider's capsule). Controls are a step lighter (`#2E2E31`), and the unreached part of a track or the selected tab a step lighter again (`#3D3C41`). That four-step ladder — black, sheet, key, lift — replaces shadows and borders entirely.

Colour enters only as **content**. Every item (a lesson, a workout, a recipe, an account, a playlist) owns a flat, saturated 16:9 poster: a two-tone ground with one simple geometric motif. Posters appear as thumbnails in rows and as one large "stage" at the top of a focus screen. And on an item's own page, one big card is flooded top-down with that item's hue. A screen therefore reads as: black, white type, charcoal controls, and a few vivid rectangles. Without posters the style looks empty.

Type is one grotesk set heavy: titles and figures 800, row titles 700, tiny labels in bold capitals. Shapes are soft and round: circles, capsules, and continuous-corner rectangles from 10 to 30pt.

The signature is the **notched rail**: a 4pt line cut by 4pt gaps into the item's parts, each segment as long as its share. It is how this style says "3 of 6", "halfway through part 4", or "5 days out of 7" — never a plain continuous progress bar, never a ring.

**Key Characteristics:**
- True black page `#000000`; one raised sheet tone `#17171A`; keys `#2E2E31`; tracks and selected tab `#3D3C41`
- No accent hue in the chrome — white fills mark the primary action, the current value and the done state
- One grotesk (SF Pro) at Heavy 800 / Bold 700; tiny labels are bold capitals with +0.7pt tracking
- A family of round controls: one large white disc flanked by charcoal discs, 46pt rounded-square keys, 38pt small discs
- The notched rail — a thin white line segmented into parts — for every kind of progress and tally
- Colour only from content: flat saturated 16:9 posters, and one hue-flooded card per item page
- Screens are full: 4–6 blocks stacked top to bottom, navigation in a small floating capsule

## 2. Color Palette & Roles

### Chrome (dark, the home mode)
- **Page** (`#000000`): the only background. Never a dark grey, never tinted.
- **Sheet** (`#17171A`): the raised tone — pinned "now" bar, the current row, stat tiles, slider capsule, bottom drawer, tab capsule.
- **Key** (`#2E2E31`): fills of discs, square keys, resting chart bars, count pills, the "current" status disc.
- **Lift** (`#3D3C41`): the unreached part of a rail, the selected tab, grab handles, inactive pager dots, grip glyphs.
- **White** (`#FFFFFF`): the accent. Primary disc and capsule button (with black `#000000` content), reached rail, slider knob, the current bar, done checks, small "next/new" pill.

### Text
- **Ink** (`#FFFFFF`): titles, figures, row titles, glyphs on keys.
- **Ink 2** (`#B8B7BC`): units beside figures, supporting lines, a row that is not yet reached.
- **Ink 3** (`#77767B`): metadata, capital labels, trailing counts and times, inactive tab glyphs.

### Content Hues (posters and the hue card only)
Never used for buttons, text, icons or chart bars. Each item or category gets one pair, a diagonal two-stop ground plus a contrasting motif ink:

| Poster | Ground (top-left → bottom-right) | Motif ink |
|--------|-------------------|-----------|
| Vermilion | `#E8452C` → `#B8220F` | `#FFE9D6`, deep disc `#7C150A` |
| Navy | `#243272` → `#121A44` | `#F7B23B`, quiet shapes `#3B4C96` |
| Teal | `#2F7479` → `#194449` | `#D7F2E8`, quiet shapes `#7FC4BE` |
| Sun | `#F6CF55` → `#EBA736` | `#1D2440` |
| Violet | `#7C5CF2` → `#4428A8` | `#F3EDFF` |
| Bone | `#EFE8DC` → `#D8CDBB` | `#23201C`, one shape `#D8452F` |
| Pink | `#F497AE` → `#E2648A` | `#4A1230` |

**Hue card ramp**: a vertical three-stop fall from the item's hue into near-black, e.g. `#E23A22` (0%) → `#A8200F` (52%) → `#3E1512` (100%); for navy `#2F3F8E` → `#1B2458` → `#12152E`. Controls on it are black at 26–30% opacity; text is white, supporting text white at 62–68%.

### Light Mode (secondary)
Page `#F2F2F4`, sheet `#FFFFFF`, keys `#E6E6EA`, text `#111113` / `#5E5D63` / `#9A999F`; the primary disc turns black. Build dark first.

### Semantic
No red/green. Done = white disc with black check. Current = the sheet tone behind the row. Not yet = a `#17171A` disc with an Ink 3 number.

## 3. Typography Rules

### Font Family
- **Everything**: `SF Pro` (system font). No serif, no rounded, no mono, no condensed.
- **Digits**: tabular figures on every time, count and value.
- **Chinese**: SF Pro has no Chinese glyphs — set Chinese in `PingFang SC`: Semibold wherever this table says 700/800, Medium for 500/600. Chinese small labels are 11pt Semibold with +0.5pt tracking (no capitals exist; do not fake them with Latin).

### Hierarchy

| Role | Size | Weight | Colour | Notes |
|------|------|--------|--------|-------|
| Hero Figure | 64pt | 800 | Ink | Units beside it 24pt 800 Ink 2, on the baseline ("4 h 35 min", "23.5 km") |
| Item Title | 36pt | 800 | White | On the hue card |
| Page Title | 32pt | 800 | Ink | Left-aligned, top of an overview screen |
| Tile Figure | 30pt | 800 | Ink | Unit 14pt 700 Ink 2 |
| Stage Title | 26pt | 800 | Ink | Centred under a stage poster |
| Part Name | 19pt | 800 | Ink | Centred name of the current part/step |
| Section Head | 17pt | 800 | Ink | With a 13pt 600 Ink 3 count at the trailing edge |
| Row Title | 16.5pt | 700 | Ink | 16pt in step rows, 15pt in compact rows and the now bar |
| Button Label | 15.5pt | 800 | Black on white | Capsule button |
| Subtitle | 13pt | 500 | Ink 3 | Under a page title; 12.5pt Ink 2 in the now bar |
| Trailing Value | 13pt | 600 | Ink 3 | Times, "3 of 6"; turns Ink when current or complete |
| Meta | 12pt | 500 | Ink 3 / Ink 2 | "2 days ago", "Step 4 of 6 · 12 min" |
| Chart Label | 11.5pt | 700 | Ink 3 | Current one Ink |
| Caps Label | 10.5pt | 700 | Ink 3 (Ink 2 as a row's second line) | CAPITALS, +0.7pt tracking |

### Principles
- **Heavy is the default voice.** Anything that is a name or a number is 700–800. Regular 400 does not appear; the lightest weight is 500 on metadata.
- **Capitals only at 10.5pt**: owner/source lines and tile labels. Never capitalise titles or buttons.
- **Centre on a focus screen, left-align on an overview.** A screen about one item centres its title and controls; lists and summaries hang from the left margin.

## 4. Component Stylings

Each entry says what it looks like, what belongs in it, and what does not.

### Buttons & Controls

**Primary Disc** — the screen's one main action
- 88pt white circle, black filled glyph 32pt (weight black). Flanked by two 58pt `#2E2E31` discs with white 19pt heavy glyphs, 34pt gaps, the row centred.
- Good for: start / pause / record / log / confirm — the verb the screen exists for, with "previous/next" or "done/skip" on the flanks.
- Not for: navigation, or a second verb. One white disc of 58pt or larger per screen.

**Capsule Button** — a labelled primary action
- 46pt tall white capsule, 18pt horizontal padding, optional 14pt black glyph + 7pt gap + label 15.5pt 800 black. Hugs its content; left-aligned in a row with square keys. Full-width only at the bottom of a form.
- Secondary: same shape in `#2E2E31` with a white label. On a hue card the secondary is black at 30%.
- Good for: "Start workout", "Add to plan", a toggled state ("✓ In rotation"). Use when the verb needs a word; otherwise prefer a disc or key.

**Square Key** — tools and toggles
- 46×46pt, 13pt continuous radius, `#2E2E31`, white 17pt semibold glyph. Rows of 2–4 with 8pt gaps. May carry a 10.5pt 600 Ink 3 caption centred 6pt below when the glyph alone is unclear.
- Good for: quick actions (timer, repeat, share, filter, add note, more).
- Not for: the main verb.

**Small Disc** — navigation and screen-level glyphs
- 38–40pt circle, `#2E2E31`, white 15pt heavy glyph (back chevron, close, calendar, refresh, search, add). On a hue card: black at 26%. Its white version (38pt, black 15pt glyph) is the action inside the now bar.

**Dotted Slider** — one continuous setting
- A 46pt-tall `#17171A` capsule. Inside, a row of dots every 7pt: 2.2pt dots, every fifth 3.8pt; dots left of the knob `#B8B7BC`, right of it `#3D3C41`. A 36pt white knob shows the current value in black (13pt 800, tabular). Optional 11pt Ink 3 glyphs at both ends (less / more), 20pt in.
- Compact form inside a tile: 30pt tall on a black capsule, 20pt knob, 8.5pt value.
- Good for: speed, pace, intensity, volume, portion size, any "how much" dial. It often shares a row with 2–3 square keys.
- Not for: progress (use the rail) or on/off (use a key that turns white).

**Pill Tag & Count Pill**
- Pill tag: white capsule, 7pt/2.5pt padding, 10.5pt 800 black — marks the one "next / new / today" row. One per list.
- Count pill: 40×30pt `#2E2E31` capsule, 13pt 800 Ink 2 ("+5").

Icons throughout are **filled, heavy** shapes (SF Symbols fill variants at semibold–heavy). With a stroke icon set, use stroke width 2.5–3 and fill closed shapes (play, pause, skip, squares).

### The Notched Rail

- A line 4pt high cut into segments by 4pt gaps; every segment has round ends. Segment widths are proportional to each part's size (equal parts → equal segments). Rest colour `#3D3C41`, reached colour white.
- **Progress mode**: white runs continuously from the left to the current position, stopping mid-segment with a square cut; a 14pt white dot marks the position when the user can scrub it. Above it, 7pt away: elapsed (or "Week 6 of 12") at the left and the total at the right, 11.5pt 600 Ink 3.
- **Tally mode**: the first N segments are wholly white ("4 of 5").
- **Mini**: 3pt high with 3pt gaps, at the bottom of the now bar.
- Good for: chapters, steps, sets, lessons, days of a week, weeks of a plan, instalments, kilometres of a goal — anything with 3–12 parts. For a quantity with no natural parts (a budget, a distance goal), cut it into 4–7 equal units.
- Not for: more than ~14 parts (group them). Never replace it with a ring, a gauge or a continuous bar.

**Part Navigator** (under a rail on a focus screen): « and » as 17pt heavy double chevrons with 10.5pt 600 Ink 3 captions below them; between, the current part name 19pt 800 over a 12pt 500 Ink 2 line ("Step 4 of 6 · 12 min").

### Posters

**Poster**
- Always 16:9, flat, drawn in code: a diagonal two-stop ground from the palette plus **one** motif from two or three primitives — a large disc, a row of rounded bars of varied height with one or two in the contrast ink, 4–5 wavy or straight stripes with dots on them, concentric rings from a corner, a staircase of blocks, two overlapping discs. Motifs are big and cropped by the frame, not centred icons.
- If the product has real images, use them in the same 16:9 frame. If it has none, give every item or category its own poster — this is where all of the screen's colour comes from.
- Not for: icons on a coloured tile, gradients behind text, emoji, photos with text overlays.

**Thumbnail** — poster in a row
- 132×74pt with 10pt radius in a media row; 96×54pt in a drawer row; 78×44pt (8pt radius) in the now bar; 64×36pt (7pt radius) in a tally row.
- Badge at the bottom-right, 5pt in: black 72% rounded rectangle (5pt radius), 5pt/2pt padding, 11pt 700 white — the item's size ("3:40", "8 km", "12 min").

**Stage Poster** — top of a focus screen
- Screen width minus 16pt, 16:9, 24pt radius. Top-right: a 38pt square of black 42% (11pt radius) with a 14pt white glyph. Bottom-left: a black 48% capsule, 10pt/6pt padding, 12pt 700 white — the live position ("Bar 44 · 3/4", "km 3.2").
- Below, centred: Stage Title 26pt 800, then a Caps Label line.

### Rows

**Media Row** — a list of items that own posters
- 10pt horizontal / 9pt vertical padding, rows inset 8pt from the screen edges, no gap or divider between rows.
- Thumbnail 132×74 → 14pt gap → title 16.5pt 700 (up to 2 lines); 4pt below, owner/category Caps Label in Ink 2; 4pt below, Meta 12pt Ink 3, optionally preceded by a Pill Tag.
- Trailing: one quiet 15pt glyph in `#3D3C41` (grip or chevron), nothing, or — when rows have a done state — a 28pt white disc with a black check on finished rows. Rows not yet reached set their title in Ink 2.
- The current/next row sits on a `#17171A` block with 19pt radius, wherever it falls in the list; all other rows are bare on black. Only that row carries the Pill Tag ("Up next", "Today").
- Good for: queues, libraries, plans, recents, search results — whenever each row is a *thing* with a size.
- Not for: settings or transactions (use step rows).

**Step Row** — parts of an item, or any compact list
- 50pt tall, 12pt horizontal padding, list inset 12pt from the screen edges, no dividers.
- Leading 28pt status disc: **done** white with a black 11pt check; **current** `#2E2E31` with a white 11pt glyph; **to do** `#17171A` with its number in 12pt 800 Ink 3. For a list with no order, use the `#2E2E31` disc with a white glyph on every row.
- 14pt gap → name 16pt 700 (Ink; Ink 2 for to-do rows) over a Caps Label; trailing value 13pt 600 Ink 3 tabular (Ink on the current row).
- The current row sits on `#17171A` with 16pt radius.
- Good for: steps, sets, lessons, checklist items, transactions, settings.

**Tally Row** — an item with its own progress
- Thumbnail 64×36 → 12pt gap → title 15pt 700 with "3 of 6" at the trailing edge (12.5pt 600 Ink 3, Ink when complete); 8pt below, a tally rail across the text column. Rows 18pt apart, on bare black.
- Good for: courses, goals, habits, budgets by category.

### Data

**Hero Figure**
- 64pt 800 white numerals with 24pt 800 Ink 2 units on the same baseline, 5pt apart, left-aligned on the text margin. No tile around it. One per screen. One short remark may sit at the trailing edge on the same baseline, 13pt 600 Ink 3 ("of 48 km").

**Bar Chart**
- Up to 7–8 columns sharing the width equally. Bars 34pt wide, 11pt radius, bottoms aligned, tallest 112–150pt. Resting bars `#2E2E31`; the current bar white.
- Value above each bar and a one-letter label below, 7pt away, 11.5pt 700 Ink 3 — both Ink for the current bar.
- A zero or future slot is a 34×10pt stub (5pt radius) in `#17171A` with no value above it.
- When the chart shares a screen with a featured card, use the compact height: tallest bar 72pt.
- No axes, gridlines, legend or plate. Never coloured bars.
- For 12–31 slots: bars 8pt wide with 4pt radius, value only on the current bar.

**Stat Tile**
- `#17171A`, 22pt radius, 116pt tall, 14pt padding; tiles in a row of two, 10pt apart.
- Top: Caps Label. 4pt below: Tile Figure 30pt 800 + unit 14pt 700 Ink 2. Bottom: one small device — a row of 9pt dots, 5pt apart, one per recent day or unit (white = hit, `#3D3C41` = missed), a compact dotted slider, or a tally rail.
- Good for: two supporting numbers under a hero figure (streak, average, pace, balance).
- Not for: the main number, or a wall of tiles — one pair per screen.

**Setting Tile** (three in a row, usually inside the hue card)
- Black 30% on a hue (or `#2E2E31` on a sheet), 13pt radius, 11pt/10pt padding; a 10.5pt glyph + 11pt 700 label at 62% white; 5pt below, the value 13.5pt 700 white.

### Surfaces

**Now Bar** — the thing in progress, pinned
- `#17171A`, 20pt radius, inset 12pt from the screen edges, 12pt/10pt padding. Thumbnail 78×44 → 12pt gap → title 15pt 700 over a 12.5pt 500 Ink 2 line → trailing 38pt white disc with the live action. 9pt below, a mini rail across the full inner width.
- In the reference it sits at the very top of every browsing screen. Use it wherever something is ongoing — a session, a running timer, an active order, a draft. If nothing is ongoing, leave it out or reuse the shape for "next up".

**Hue Card** — an item's own header
- 30pt radius, inset 12pt, 16pt padding, filled with the hue ramp. Top row: two 38pt black-26% discs (back at left, one action at right). Then Item Title 36pt 800; 12pt below, a 46pt round mark (tone-on-tone) beside the owner 16pt 700 and a 12.5pt 500 white-68% facts line; then a white capsule button with one or two black-30% square keys; then a 11.5pt 700 white-62% label over three setting tiles.
- **Short form** (a featured item on a home screen — "next session", "today's plan"), about 160pt tall: a Caps Label in white 62% saying what it is → 6pt → the title at 30pt 800 → 6pt → one facts line → 14pt → capsule button + one or two black-30% square keys. No discs, no tiles.
- Good for: the head of a detail page (full form) or one featured item (short form).
- One hue card per screen, always tied to a real item and its poster hue. Not for banners, promos or section backgrounds.

**Bottom Drawer**
- Screen width minus 16pt, `#17171A`, top corners 30pt, running off the bottom edge. A 38×5pt `#3D3C41` handle 9pt from the top; a header row of glyph · 15pt 800 centred title · glyph in Ink 3; then one compact media row (96pt thumbnail, 15pt title, Caps Label, trailing count pill).
- Good for: a peek at what comes next under a focus screen.

**Search / Text Field** (not in the reference): a 46pt `#17171A` capsule, 16pt Ink 3 magnifier, 15pt 500 Ink 3 placeholder. No border, no focus ring.

### Navigation

**Overview Header** (tab-root screens): Page Title 32pt 800 at the 20pt margin with a 13pt 500 Ink 3 subtitle 2pt below; one 40pt small disc at the trailing edge.

**Centred Header** (pushed or modal screens): a 38pt small disc at each end (16pt margins) and, between them, an 18pt 800 title over a 12pt 500 Ink 3 summary ("6 items · 25 min").

**Tab Capsule**
- A floating `#17171A` capsule centred at the bottom, 6pt padding, with a 1pt white-8% edge (the only stroke in the system). Slots 64×44pt, 6pt apart; each holds an 18pt filled glyph. Selected: a `#3D3C41` capsule filling the slot, white glyph. Others: Ink 3 glyph, no fill.
- Its bottom edge is 26pt above the screen's bottom edge (14pt on a phone with no home indicator). Behind it, pinned to the bottom, a 144pt-tall fade: transparent at the top, solid black from its midpoint down — rows must not be readable beside or below the capsule.
- The reference has three glyph-only tabs. For four or five, narrow the slots to 52pt. If labels are required, put a 10pt 700 label 2pt under each glyph in a 50pt-tall slot; keep the capsule.
- Glyphs: fill only solid shapes (house, flag, person, stack, bars); leave open shapes stroked at 2.5.

**Floating Action** (not in the reference): a 56pt white disc with a black 22pt heavy glyph, on the tab capsule's centre line, 20pt from the trailing edge. No shadow. It counts as the screen's white disc.

## 5. Layout Principles

### Spacing System
- Base unit 2pt; common steps 4, 6, 8, 10, 12, 14, 16, 20, 24.
- Raised surfaces (now bar, hue card, step lists) are inset **12pt**; bare text and charts sit on a **20pt** margin; a stage poster and bottom drawer are inset 8pt.
- Between blocks: 12–24pt. Section head → its content: 12–14pt.

### Screen Archetypes
The reference shows four shapes. Map a screen onto the nearest one, then swap blocks as the product needs.
1. **Focus deck** — stage poster → centred title + caps line → rail with times → part navigator → dotted slider + square keys → disc row → bottom drawer. One item being done right now.
2. **Queue** — now bar → centred header → media rows (first one on the sheet, tagged) → tab capsule over a fade.
3. **Summary** — overview header → hero figure → bar chart → two stat tiles → section head → tally rows → tab capsule.
4. **Item page** — now bar → hue card → section head with count → one rail → step rows.

### A Typical Home Screen
For "summary number + small chart + quick actions + recent list + tabs", top to bottom:
1. Overview header: Page Title with a date subtitle, one small disc (calendar / profile) at the right.
2. Hero figure with units; directly under it the 7-bar chart *or* a full-width tally rail (not both).
3. The featured item — what is next or in progress: a hue card in its short form (title, facts line, capsule button + one or two square keys), or a now bar if it is merely ongoing. This block is the screen's colour.
4. Two stat tiles.
5. Quick actions, if not already in the hue card: a row of square keys with captions, or a dotted slider plus keys.
6. Section head with count → 2–4 media rows (or tally rows) of recent items, the first on the sheet. Let the list run under the tab capsule's fade.
7. Tab capsule floating at the bottom; a floating action disc beside it only if adding is the core verb.

Not every block is needed. The first viewport must show the recent list's head and at least one whole row above the tab capsule — on an 850pt-tall phone that means the compact chart, the short hue card, and either the stat tiles *or* the quick-action row, not both. Keep at least one poster or hue card on every screen.

### Whitespace Philosophy
- **Black is the gap.** Blocks are separated by black space, never by rules.
- **Full, not airy.** If a screen ends half-way, add the next most useful block rather than stretching anything.
- **One raised thing per group.** In a list only the current row is on the sheet; a column of identical grey cards is not this style.

### Border Radius Scale
5pt badge · 7–10pt thumbnails · 13pt keys and setting tiles · 16–20pt current rows and the now bar · 22pt stat tiles · 24pt stage poster · 30pt hue card and drawer · capsules and circles for controls. All continuous corners; nothing is square.

## 6. Depth & Elevation

| Level | Treatment | Use |
|-------|-----------|-----|
| Page | `#000000` | Everything bare: titles, charts, ordinary rows |
| Sheet | `#17171A` fill | Current row, now bar, stat tiles, slider, drawer, tab capsule |
| Key | `#2E2E31` fill | Discs, square keys, resting bars |
| Lift | `#3D3C41` fill | Selected tab, unreached rail |
| Accent | `#FFFFFF` fill | Primary disc, capsule button, reached rail, current bar, done check |

No shadows, glows, blurs or glass. No borders or dividers — the tab capsule's 1pt white-8% edge is the single exception. The only gradients are inside posters, the hue card, and the fade behind the tab capsule. Sheets and menus are `#17171A` panels with 30pt top corners over a black 50% scrim.

## 7. Do's and Don'ts

### Do
- Paint the page `#000000` and lift only current things onto `#17171A`
- Make white the accent: at most one large white disc or capsule per screen (a browsing screen may have none), plus white for reached/current/done data
- Set names and numbers at 700–800; keep metadata at 500–600 in `#77767B`
- Show progress as a notched rail, with the count in type beside it
- Give every item a flat 16:9 poster and let posters and one hue card carry all colour
- Fill the screen with four to six blocks; float navigation in the tab capsule

### Don't
- Don't add an accent hue to the chrome — no coloured buttons, links, icons, chart bars or status text
- Don't use shadows, strokes, dividers, glass or gradients on controls and sheets
- Don't put every row or block on a card; don't nest a sheet inside a sheet
- Don't draw a ring, gauge, donut or continuous progress bar where a rail fits
- Don't flood more than one card with hue, and never with a colour that isn't the item's own
- Don't leave a screen without any poster or hue card — all-grey screens miss the style

## 8. Responsive Behavior

- **Widths**: 393–402pt is the reference. On 375pt drop a list's last row rather than shrinking type; on 430pt+ open block gaps to 20–24pt and raise the tallest bar to 150pt.
- **Touch targets**: discs and keys are ≥38pt drawn with a 44pt hit area; rows are full-width taps.
- **Safe areas**: black runs under the status bar and home indicator; the first block starts 4–8pt below the top inset; status bar content is light.

## 9. Agent Prompt Guide

### Quick Color Reference
- Page `#000000` · Sheet `#17171A` · Key `#2E2E31` · Lift `#3D3C41`
- Text `#FFFFFF` / `#B8B7BC` / `#77767B`
- Accent: `#FFFFFF` with `#000000` content
- Poster grounds: `#E8452C→#B8220F` · `#243272→#121A44` · `#2F7479→#194449` · `#F6CF55→#EBA736` · `#7C5CF2→#4428A8` · `#EFE8DC→#D8CDBB` · `#F497AE→#E2648A`
- Hue card: `#E23A22 → #A8200F (52%) → #3E1512`, controls black 26–30%
- Badge: black 72%

### Example Component Prompts
- "Build a summary screen on `#000000` with 20pt margins: a 32pt heavy white title with a 13pt medium `#77767B` subtitle and a 40pt `#2E2E31` disc at the right. A hero figure '23' 64pt heavy white + 'km' 24pt heavy `#B8B7BC`. Seven bars 34pt wide, 11pt radius, `#2E2E31`, tallest 112pt, today's bar white; value above and weekday letter below in 11.5pt bold `#77767B` (white for today). Two `#17171A` tiles, 22pt radius, 116pt tall: caps label 10.5pt bold `#77767B` +0.7 tracking, figure 30pt heavy with a 14pt bold `#B8B7BC` unit, and a row of seven 9pt white dots at the bottom."

### Iteration Guide
1. The page is `#000000`; only current things are on `#17171A` — if most of the screen is grey cards, strip them back to bare rows
2. Count the hues in the chrome: zero. Colour lives in posters and one hue card
3. Count the posters: at least one per screen, 16:9, flat, with a big simple motif
4. White marks the one action and the current/done data — a white disc or capsule, the reached rail, today's bar
5. Names and numbers are Heavy/Bold; small labels are 10.5pt bold capitals in `#77767B`
6. Progress is a notched rail with its count in type — no rings, no continuous bars
7. Controls are discs, 46pt square keys and capsules in `#2E2E31`; nothing has a shadow or a border
8. The screen is full to the bottom and navigation floats in a small capsule over a fade
