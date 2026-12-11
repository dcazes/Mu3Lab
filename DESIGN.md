---
name: Mu3Lab
description: A calm control panel for a home server
colors:
  accent: "#5e6ad2"
  neutral-bg: "#fbfbfc"
  surface: "#ffffff"
  border: "#e7e7ec"
  text: "#1b1c20"
  text-secondary: "#5d616a"
  text-tertiary: "#686c75"
  ok: "#1c9b59"
  attention: "#c07a0c"
  danger: "#d33f2c"
  idle: "#a0a4ac"
typography:
  body:
    fontFamily: "Inter Variable, Inter, system-ui, sans-serif"
    fontSize: "14px"
  title:
    fontFamily: "Inter Variable, Inter, system-ui, sans-serif"
    fontSize: "22px"
    fontWeight: 600
rounded:
  sm: "6px"
  md: "8px"
  lg: "12px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "16px"
  lg: "24px"
  xl: "32px"
---

# Design System: Mu3Lab

## Overview

**Creative North Star: "A calm control panel."** Quiet until something needs you. Opening an app is the main job; state is readable at a glance; one thing stands out only when it should.

**Key Characteristics:** calm neutral greys, one accent, light and dark; pictures drawn from live data; few boxes; plain words.

## Colors

Tokens live in `dashboard/src/styles/tokens.css`; use them, never literal colours. People choose their own accent and theme, so nothing may depend on the default indigo.

### Named Rules
**The Tone Rule.** Grey: stopped, asleep or off on purpose, or just information. Amber: someone should do something. Red: something failed or data is at risk. Green: working. A sleeping machine is grey; a backup two weeks late is amber; a failed drive is red.

**The No-Fade Rule.** Don't dim whole rows or figures with opacity; use the secondary text colours, which meet 4.5:1.

## Typography

Inter. Only the `--text-*` steps; nothing under 11px. One `h1` per page, headings in order.

## Layout

Phone first for household pages, computer first for server pages. No sideways scrolling at 375px.

**The Page Rule.** Title, then (on Settings, Apps and People) one status sentence with one picture, then content. Home, Calendar and Chat go straight to content. The help link sits beside the title.

**The Picture Rule.** A picture is a small drawing of live data that answers the sentence: a drive bar, a memory meter, a row of runs, a flow, a map of machines. Never a photo or decoration. Nothing to measure means sentence only.

**The Box Rule.** A card only around something you can act on; everything else is an open section with dividers.

**The Fold Rule.** Long lists show what is running or needs you; the rest folds behind "N more".

## Elevation & Depth

Flat with borders. Shadows only for what floats: dialogs, menus, toasts.

## Shapes

`--radius-sm`, `--radius`, `--radius-lg`, all scaled by the person's roundness.

## Components

- **Choices:** 2 to 4 are side-by-side buttons; longer lists use the Mu3Lab picker, not the browser's dropdown.
- **Filters:** one row of side-by-side buttons above a list, "All" first and "Errors" last where things can fail.
- **Saving:** a single switch saves at once, with Undo. A form with several fields has one Save bar at the bottom of the page.
- **Dialogs:** focus returns to what opened them; a destructive confirmation starts on Cancel.
- **State:** the shared badge and dot, with a plain word.

## Do's and Don'ts

- **Do** offer the next step where a problem is shown.
- **Do** show one time for one fact, in one date format.
- **Don't** offer an action that cannot work right now; say why instead.
- **Don't** show commands or acronyms without the plain version.
- **Don't** add custom CSS options; customisation is through settings.
