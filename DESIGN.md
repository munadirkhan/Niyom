---
name: Niyom Desk
description: Charcoal blotter for a read-only equity-perp desk monitor.
colors:
  bg: "#0b0c0e"
  bg-2: "#101215"
  panel: "#14171b"
  track: "#1c2026"
  thead: "#12151a"
  hover: "#191d22"
  line: "#2a2f36"
  line-strong: "#3a414b"
  scroll: "#2c323a"
  text: "#e7e2d8"
  muted: "#9aa1aa"
  up: "#3f9a6c"
  down: "#c45b4c"
  warn: "#c4a15a"
  warn-bg: "#2a2418"
  kill: "#d2654f"
  focus: "#d7c7a3"
  select: "#3a3326"
typography:
  display:
    fontFamily: "Fragment Mono, ui-monospace, monospace"
    fontSize: "18px"
    fontWeight: 400
    lineHeight: 1.35
    letterSpacing: "-0.01em"
  headline:
    fontFamily: "Schibsted Grotesk, Segoe UI, sans-serif"
    fontSize: "13px"
    fontWeight: 600
    lineHeight: 1.35
    letterSpacing: "0.08em"
  title:
    fontFamily: "Schibsted Grotesk, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.35
    letterSpacing: "0.04em"
  body:
    fontFamily: "Schibsted Grotesk, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.35
    letterSpacing: "0em"
  label:
    fontFamily: "Schibsted Grotesk, Segoe UI, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.35
    letterSpacing: "0em"
  data:
    fontFamily: "Fragment Mono, ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.35
    letterSpacing: "0.04em"
rounded:
  none: "0px"
spacing:
  2xs: "2px"
  xs: "4px"
  sm: "6px"
  md: "8px"
  lg: "10px"
  xl: "12px"
  2xl: "14px"
  3xl: "16px"
components:
  pill:
    backgroundColor: "transparent"
    textColor: "{colors.text}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    padding: "2px 7px"
  sim-tape:
    backgroundColor: "{colors.warn-bg}"
    textColor: "{colors.warn}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    padding: "4px 8px"
  kill:
    backgroundColor: "transparent"
    textColor: "{colors.text}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    padding: "6px 10px"
  kill-hover:
    backgroundColor: "transparent"
    textColor: "{colors.text}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    padding: "6px 10px"
  kill-confirm:
    backgroundColor: "transparent"
    textColor: "{colors.warn}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    padding: "6px 10px"
  kill-engaged:
    backgroundColor: "transparent"
    textColor: "{colors.kill}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    padding: "6px 10px"
  panel:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
  metric-value:
    backgroundColor: "transparent"
    textColor: "{colors.text}"
    typography: "{typography.display}"
  table-header:
    backgroundColor: "{colors.thead}"
    textColor: "{colors.muted}"
    typography: "{typography.label}"
    padding: "7px 10px"
  table-row-hover:
    backgroundColor: "{colors.hover}"
    textColor: "{colors.text}"
  rail:
    backgroundColor: "{colors.bg-2}"
    textColor: "{colors.muted}"
    padding: "10px 16px"
---

# Design System: Niyom Desk

## Overview

**Creative North Star: "The Night Blotter"**

Niyom is a single-viewport Operate desk: charcoal ground, hairline rules, warm off-white figures, and Fragment Mono for every measured number. The first screen is a blotter, not a marketing dashboard. Mode, heartbeat, UTC, and the kill latch sit on the top rail; a compact seven-cell metric strip follows; the equity path and the risk kernel share the stage; positions, signals, and risk decisions fill the tables below.

Density is tight. Surfaces stay square and flat. Bid green and ask red appear on signed values and on the last-point of the equity curve. Amber marks a limit that is near, a stale heartbeat, a resize verdict, the SIM / MOCK tape, and fallback banners. The kill latch uses a hotter coral only when engaged.

The shipped desk matches the pinned brief: dark theme, tight type, precise numbers, subtle borders, no cartoon chrome. Panel titles are the headings themselves, set in 13px uppercase with 0.08em tracking.

**Key Characteristics:**
- Charcoal field (`#0b0c0e`) with one-step panel charcoal (`#14171b`) and 1px hairlines
- Warm paper text (`#e7e2d8`) and cool slate labels (`#9aa1aa`)
- Schibsted Grotesk for UI copy; Fragment Mono for figures, pills, tape, and the kill latch
- Square corners, no shadows, tonal steps instead of lift
- Signed color only on signed numbers; amber only for caution, mock, and near-limit states

## Colors

A dark blotter palette: cool charcoal surfaces, warm paper type, and three restrained chromatics for sign, caution, and halt.

### Primary
- **Bid Green** (`#3f9a6c`): Positive signed PnL, positive bias, and the daily-loss budget fill while usage is under 60%. Also the equity-curve last-point when the series finished at or above its open.

### Secondary
- **Ask Red** (`#c45b4c`): Negative signed PnL, negative bias, funding paid when the book paid funding, budget fill at or above 100%, and hold bars after the clock has gone negative. Also the equity-curve last-point when the series finished below its open.

### Tertiary
- **Limit Amber** (`#c4a15a`): Near-limit and caution. Daily-loss figures when PnL is negative or the stop has fired, budget fill from 60% to under 100%, hold clocks under 12 hours, heartbeat older than 180s, resize verdicts, engaged kill readout, SIM / MOCK tape, fallback banner, and the kill latch in confirm.
- **Halt Coral** (`#d2654f`): Kill latch only, when `aria-pressed` is true.

### Neutral
- **Charcoal Ground** (`#0b0c0e`): Page background and scrollbar track.
- **Rail Charcoal** (`#101215`): Status rail and event tape.
- **Panel Ink** (`#14171b`): Curve, risk, and table panels.
- **Track Well** (`#1c2026`): Budget and hold bar tracks.
- **Header Ink** (`#12151a`): Sticky table headers.
- **Row Hover** (`#191d22`): Table body row hover.
- **Hairline** (`#2a2f36`): Default 1px rules, chart grid, bar borders.
- **Strong Hairline** (`#3a414b`): Pill and kill-latch borders.
- **Scroll Thumb** (`#2c323a`): WebKit scrollbar thumb.
- **Warm Paper** (`#e7e2d8`): Primary text, brand mark, equity-curve stroke, default hold-bar fill.
- **Cool Slate** (`#9aa1aa`): Labels, secondary rail copy, table headers, tape, chart axis labels.
- **Amber Wash** (`#2a2418`): SIM / MOCK tape fill.
- **Focus Straw** (`#d7c7a3`): `:focus-visible` outline and caret.
- **Select Umber** (`#3a3326`): `::selection` background.

### Named Rules
**The Signed Color Rule.** Bid green and ask red paint signed values, signed bias, funding paid, budget/hold fills at their thresholds, and the curve’s last point. Side, approve, and veto stay warm paper.

**The Amber Caution Rule.** Amber is reserved for caution, mock labeling, and near-limit clocks. It is never a brand accent and never a fill for ordinary chrome.

## Typography

**Display Font:** Fragment Mono (with ui-monospace, monospace)
**Body Font:** Schibsted Grotesk (with Segoe UI, sans-serif)
**Label/Mono Font:** Fragment Mono (with ui-monospace, monospace)

**Character:** Grotesk UI copy stays quiet and compact. Mono carries every figure, clock, pill, tape, and the kill latch. The page sets `font-variant-numeric: tabular-nums` on body and on mono.

### Hierarchy
- **Display** (400, 18px, 1.35, -0.01em): Metric-strip values. Drops to 15px at 720px and wraps.
- **Headline** (600, 13px, 1.35, 0.08em, uppercase): Panel titles (Equity curve, Risk kernel, Open positions, Recent signals, Risk decisions) and the max-hold countdown heading.
- **Title** (600, 14px, 1.35, 0.04em): Brand name on the rail.
- **Body** (400, 14px, 1.35): Page default, risk-grid values, table cells at 13px.
- **Label** (400, 12px, 1.35): Metric labels, brand subtitle, risk terms, budget labels, table headers (weight 500).
- **Data** (400, 12px, 1.35, 0.04–0.06em): Pills (0.06em), SIM tape, kill latch, banner, event tape, chart axis (10px).

### Named Rules
**The Tabular Figure Rule.** Every measured number uses Fragment Mono and tabular figures. Labels and prose stay in Schibsted Grotesk.

**The Compact Ramp Rule.** The largest type on the desk is the 18px metric value. Hierarchy comes from weight, tracking, and mono vs sans, not from display-scale headlines.

## Layout

The desk is a full-width six-row grid: rail, optional banner, metric strip, stage, tables, event tape. Horizontal overflow is clipped. Grid children set `min-width: 0` so tables and the curve can shrink.

The rail is `auto 1fr auto` with 16px gap and 10px 16px padding. The metric strip is seven equal columns. The stage is `minmax(0, 1.7fr) minmax(280px, 0.9fr)` with a 320px minimum height; the curve SVG is 280px tall. Risk internals are a 2×2 term grid, then the daily-loss budget, then hold rows (`92px 1fr auto`). Positions sit full width; signals and decisions split 1fr 1fr.

Spacing rhythm is 4 / 6 / 8 / 10 / 12 / 14 / 16px. Panel heads pad 10px 14px 8px. Table cells pad 7px 10px. Metric cells pad 10px 14px 11px.

At 1100px the metric strip becomes four columns, and the rail, stage, and split stack to one column. At 720px the metric strip becomes two columns, rail padding tightens to 10px 12px, the kill latch goes full width, the curve drops to 220px, and hold rows use a 78px first column.

## Elevation & Depth

The desk is flat. Depth is tonal: ground, rail, panel, header, track, and hover are adjacent charcoals separated by 1px hairlines. There are no box-shadows.

### Named Rules
**The Hairline Depth Rule.** Separation is a 1px `#2a2f36` rule. Surfaces do not lift, blur, or cast shadow.

## Shapes

Every corner is square (`0px`). Pills, the SIM tape, the kill latch, budget tracks, hold tracks, and panels share that rectangle. The brand mark is a 10×22px warm-paper bar. Budget and hold tracks are 6px tall with a 1px hairline. The curve is a 1.4px stroke with a 2.4px last-point dot.

### Named Rules
**The Square Desk Rule.** Radius stays 0. Controls, chips, bars, and panels keep hard corners.

## Components

Quiet blotter controls: hairline borders, mono labels, no fill except the SIM tape.

### Buttons
- **Shape:** Square, 1px strong hairline, transparent fill, 6px 10px padding, Fragment Mono 12px / 0.04em.
- **Primary:** The kill latch is the only button. Armed: warm paper text on transparent, strong hairline.
- **Hover / Focus:** Hover shifts the border to warm paper. Focus-visible is a 1px focus-straw outline, 2px offset.
- **Confirm:** Border and text switch to limit amber; label asks to confirm halt.
- **Engaged:** Border and text switch to halt coral; `aria-pressed` is true.

### Chips
- **Style:** Mode and status pills are transparent with a 1px strong hairline, 2px 7px padding, Fragment Mono 12px / 0.06em, warm paper text.
- **State:** SIM / MOCK tape uses amber wash fill, amber border, amber mono 12px / 0.04em. Hidden unless the snapshot source is mock.

### Cards / Containers
- **Corner Style:** Square.
- **Background:** Panel ink.
- **Shadow Strategy:** None; see Elevation.
- **Border:** 1px hairline between neighbors; panel heads have a bottom hairline.
- **Internal Padding:** Heads 10px 14px 8px; budget 12px 14px; holds 0 14px 12px.

### Inputs / Fields
The desk has no text fields. Keyboard focus still uses the 1px focus-straw outline. Selection uses select umber on warm paper. The caret is focus straw.

### Navigation
The status rail is the only navigation chrome: brand mark and name, PAPER/LIVE and RUNNING pills, run id, heartbeat, UTC clock, optional SIM tape, kill latch. Background is rail charcoal with a bottom hairline. At 1100px the three rail columns stack; at 720px actions wrap and the kill latch spans the width.

### Metric Strip
Seven cells divided by right hairlines. Label in cool slate 12px; value in Fragment Mono 18px. Day PnL carries a 12px signed percent underneath. Positive and negative signed metrics take bid green or ask red.

### Equity Curve
Panel-ink field. Four horizontal hairline gridlines. Axis labels in Fragment Mono 10px cool slate. Series stroke is warm paper at 1.4px. Last point is a 2.4px bid-green or ask-red dot. Empty state is cool-slate mono: “No equity snapshots yet.”

### Risk Kernel
2×2 definition grid with hairline cells. Daily-loss budget is a 6px track; fill is bid green under 60%, amber from 60%, ask red at 100%. Hold rows show symbol, a 6px track (warm paper, amber under 12h, ask red when overdue), and a mono countdown.

### Tables
Full-width, 13px, nowrap cells, 7px 10px padding, bottom hairlines. Headers are sticky, 12px / 500, cool slate on header ink. Numeric columns are right-aligned Fragment Mono. Row hover is row-hover charcoal. Empty rows are cool slate.

### Event Tape
Bottom rail-charcoal strip, 7px 16px padding, Fragment Mono 12px cool slate, single-line ellipsis.

## Do's and Don'ts

### Do:
- **Do** keep the page on charcoal ground (`#0b0c0e`) with panel ink (`#14171b`) and 1px hairlines (`#2a2f36`).
- **Do** set measured numbers in Fragment Mono with tabular figures, and UI labels in Schibsted Grotesk.
- **Do** paint bid green (`#3f9a6c`) and ask red (`#c45b4c`) on signed values, and amber (`#c4a15a`) on caution, mock, and near-limit states.
- **Do** keep corners square and surfaces flat, using tonal charcoal steps instead of shadow.
- **Do** theme selection (`#3a3326`), caret and focus (`#d7c7a3`), and the scrollbar thumb (`#2c323a`) from the palette.
- **Do** stack the rail, stage, and split at 1100px, and collapse the metric strip to two columns at 720px.

### Don't:
- **Don't** use bid/ask color for side, approve, veto, or ordinary chrome.
- **Don't** introduce rounded cards, drop shadows, glass, or gradient fills.
- **Don't** scale metric values into hero KPI type; 18px is the ceiling.
- **Don't** set body copy in monospace; mono is for figures, clocks, pills, tape, and the kill latch.
- **Don't** hide mock books; the SIM / MOCK tape stays amber and visible whenever the source is synthetic.
- **Don't** rely on color alone for signed figures; keep the plus/minus sign in the formatted number.
