---
name: Mu3Lab
description: A calm control panel for a home server
colors:
  accent: "#5e6ad2"
  neutral-bg: "#edeef7"
  surface: "#ffffff"
  border: "#e6e8f1"
  text: "#1a1c26"
  text-secondary: "#50556a"
  text-tertiary: "#5c6176"
  ok: "#1c9b59"
  attention: "#c07a0c"
  danger: "#d33f2c"
  idle: "#9a9fae"
typography:
  body:
    fontFamily: "Inter Variable, Inter, system-ui, sans-serif"
    fontSize: "15px"
  title:
    fontFamily: "Inter Variable, Inter, system-ui, sans-serif"
    fontSize: "30px"
    fontWeight: 700
rounded:
  sm: "9px"
  md: "12px"
  lg: "20px"
  pill: "20px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "16px"
  lg: "24px"
  xl: "32px"
---

# Design System: Mu3Lab

## Overview

**Creative North Star: "Bright tiles."** It feels like a phone's home screen: a softly tinted page, white rounded cards, big solid-colour app icons. Quiet until something needs you. Opening an app is the main job; how things stand is readable at a glance; one thing stands out only when it should.

**Key Characteristics:** a page tinted with the person's accent, light and dark; cards without outlines; colour carried by the app icons; one status sentence per page; plain words.

## Colors

Tokens live in `dashboard/src/styles/tokens.css`; use them, never literal colours. People choose their own accent and theme, so nothing may depend on the default indigo: `lib/themes.ts` tints the page and cards with the accent (`surfaceTokens`), and `components/shared.test.tsx` checks that every shade of text reads at 4.5:1 on all of them.

App icons are solid tiles in the app's own colour with a white symbol, darkened where needed so the symbol reads (3:1). People can still choose plain or one-colour icons.

### Named Rules
**The Tone Rule.** Grey: stopped, asleep or off on purpose, or just information. Amber: someone should do something. Red: something failed or data is at risk. Green: working. Blue: busy, or an update is ready. A sleeping machine is grey; a backup two weeks late is amber; a failed drive is red.

**The No-Fade Rule.** Don't dim whole rows or figures with opacity; use the secondary text colours, which meet 4.5:1.

## Typography

Inter. Only the `--text-*` steps; nothing under 11px. One `h1` per page, large and bold (`--text-3xl`, 700), headings in order. Titles in sentence case, never capitals.

## Layout

Phone first for household pages, computer first for server pages. No sideways scrolling at 375px.

**The Page Rule.** Title, then one plain status sentence with a dot, then content. The sentence carries no coloured band: it turns bold when something is amber or red. A picture, if there is one, sits in a card below it. Longer explanations go under "How this works" beside the title, not on the page. Home and Calendar go straight to content.

**The Picture Rule.** A picture is a small drawing of live data that adds to the sentence: a drive bar, a memory meter, a row of runs, a map of machines. Never a photo or decoration, and never the same numbers a second time. Nothing to measure means sentence only.

**The Box Rule.** One card per subject; never a box inside a box. Apps share one card with headings between them, not a frame each.

**The Fold Rule.** Long lists show what is running or needs you; the rest folds behind "N more". Apps behind the scenes sit in one closed "AI & system" group.

**The Row Rule.** A setting is a row: its name on the left, how it is now on the right. A row opens its form in place, leads to a page, or carries its own switch or button. Use `RowGroup` and `SettingRow` (`components/SettingRow.tsx`).

**The Settings Rule.** Settings opens on a front page: a search box, what needs you, then every setting in its group (You, Household, Chat & voice, This server) with its current value. A new page gets an entry in `features/settings/sections.ts`, with the other words people would search for, and a value in `settingValues.ts`. Settings pages keep one readable column (820px).

**The Widget Rule.** A widget is a card: its icon tile and name, its figures, then a foot with the computer it runs on and how old the figures are ("4 min ago", a date once over a day). It opens on the last figures, never on a spinner, and never clears them when its app stops or its computer sleeps: the colour drains, the words stay readable. Everything about it (size, settings, refresh, move, remove) is in its "⋯" menu, without an edit mode; what can't be asked back gets Undo instead of a question.

**The Computer Rule.** With several computers, each one but home has a colour, used for its heading, its name and a breath of its widgets' background. The heading says whether it is awake and carries the one Wake button. With a single computer, none of this shows.

**The Phone Bar Rule.** Five buttons at most. Settings is in the person's menu at the top.

## Elevation & Depth

Cards stand out by colour and one soft shadow (`--shadow-card`), with no outline (`--card-border` is clear). In dark mode the lighter card is enough, so there is no shadow. The Outlined card style (a theme's, or the person's choice) swaps the shadow for a line; Frosted lets a theme's backdrop through. Stronger shadows are for what floats: dialogs, menus, toasts, an app's details.

On a backdrop, words never sit straight on the picture: the greeting, tabs and notices each have a solid surface.

## Shapes

`--radius-sm`, `--radius`, `--radius-lg` (cards), and `--radius-pill` for buttons, chips and switches, all scaled by the person's roundness.

## Components

- **Choices:** 2 to 4 are side-by-side buttons; longer lists use the Mu3Lab picker, not the browser's dropdown.
- **Needs you:** everything waiting on the person in one card (`NeedsYou`): what, why, and a button named for where it leads. The first two show, the rest fold.
- **App tiles:** a click opens the app; "⋯" shows its details over the page's edge, where nothing moves or dims. An app that can't open now shows its details on a click.
- **Filters:** one row of pill buttons above a list, each with how many it finds, "All" first. Only filters that find something are shown.
- **People:** a card each, with their own colour; opening one lists everything that can be changed about them.
- **Saving:** a single switch saves at once, with Undo. A form with several fields has one Save bar at the bottom of the page.
- **Dialogs:** focus returns to what opened them; a destructive confirmation starts on Cancel.
- **State:** the shared badge and dot, with a plain word.

## Do's and Don'ts

- **Do** offer the next step where a problem is shown.
- **Do** show one time for one fact, in one date format.
- **Don't** offer an action that cannot work right now; say why instead.
- **Don't** show commands or acronyms without the plain version.
- **Don't** put a coloured band or a bar down one side of a box to say something is wrong; the dot and the words do that.
- **Don't** hide something people use, such as updates or backups, under Advanced; that is for logs, ports and containers.
- **Don't** add custom CSS options; customisation is through settings.
