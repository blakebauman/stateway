---
name: stateway workbench
description: The Workbench. A neutral, ink-on-paper surface where builders and governors work on the same change.
colors:
  paper: "oklch(1 0 0)"
  ink: "oklch(0.145 0 0)"
  primary: "oklch(0.205 0 0)"
  primary-foreground: "oklch(0.985 0 0)"
  muted: "oklch(0.97 0 0)"
  muted-foreground: "oklch(0.52 0 0)"
  rule: "oklch(0.922 0 0)"
  sheet: "oklch(0.985 0 0)"
  node-border: "oklch(0.85 0 0)"
  violet: "oklch(0.49 0.16 310)"
  link: "oklch(0.47 0.13 256)"
  destructive: "oklch(0.48 0.185 27.325)"
  ok: "oklch(0.455 0.105 152)"
  wait: "oklch(0.49 0.115 62)"
  bad: "oklch(0.5 0.185 28)"
  undo: "oklch(0.485 0.135 42)"
  idle: "oklch(0.48 0 0)"
  paper-dark: "oklch(0.145 0 0)"
  ink-dark: "oklch(0.985 0 0)"
  card-dark: "oklch(0.205 0 0)"
  primary-dark: "oklch(0.922 0 0)"
  muted-dark: "oklch(0.269 0 0)"
  muted-foreground-dark: "oklch(0.708 0 0)"
  violet-dark: "oklch(0.75 0.09 305)"
  link-dark: "oklch(0.76 0.11 250)"
typography:
  headline:
    fontFamily: "Inter Variable, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: 1.33
  title:
    fontFamily: "Inter Variable, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.3
  body:
    fontFamily: "Inter Variable, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.43
  label:
    fontFamily: "Inter Variable, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "0.6875rem"
    fontWeight: 500
    lineHeight: 1.4
    letterSpacing: "0.05em"
  mono:
    fontFamily: "IBM Plex Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "0.75rem"
    fontWeight: 400
    lineHeight: 1.33
rounded:
  sm: "0.375rem"
  md: "0.5rem"
  lg: "0.625rem"
  xl: "0.875rem"
  2xl: "1.125rem"
  4xl: "1.625rem"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "5": "20px"
  "6": "24px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.4xl}"
    height: "36px"
    padding: "0 12px"
  button-outline:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.4xl}"
    height: "36px"
    padding: "0 12px"
  button-outline-hover:
    backgroundColor: "{colors.muted}"
  button-ghost-hover:
    backgroundColor: "{colors.muted}"
  button-destructive:
    textColor: "{colors.destructive}"
    rounded: "{rounded.4xl}"
    height: "36px"
    padding: "0 12px"
  badge:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    rounded: "{rounded.4xl}"
    height: "20px"
    padding: "2px 8px"
  input:
    textColor: "{colors.ink}"
    rounded: "{rounded.4xl}"
    height: "36px"
    padding: "4px 12px"
  card:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.2xl}"
    padding: "20px"
  nav-item:
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.lg}"
    padding: "6px 8px"
  nav-item-hover:
    backgroundColor: "{colors.muted}"
  canvas-node:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.xl}"
    width: "208px"
    padding: "8px 12px"
  code-block:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.xl}"
    padding: "16px"
---

# Design System: stateway workbench

## Overview

**Creative North Star: "The Workbench"**

The workbench is a builder's surface. The canvas, the editors and the conversation with the drafting
agent lead; everything else is a tool laid within reach. Governance is on the same bench: a risk
rating, an approver's decision and a version's digest sit beside the work they describe, in the
same type and on the same paper, not in a separate place with a separate look.

The surface is neutral so the work is what has colour. Greys carry no tint. Controls are quiet and
exact: soft-edged, fully round, and never louder than the content they act on. Precision shows in
alignment, tabular figures, monospaced digests and status colours that each mean one thing.

**Key Characteristics:**

- Ink on paper: untinted neutrals, one accent, signal colours reserved for status.
- Quiet and exact controls: pills that recede, one ink-filled primary action.
- Mono for anything a machine issued: digests, ids, code, JSON.
- Light and dark from the same tokens, chosen by the person or their system.
- Every motion has a reduced-motion form that holds still.

## Colors

Untinted greys from white to near-black, with one violet and a small set of status signals. Values
are OKLCH in `packages/ui/src/theme.css`, which is the source; the frontmatter mirrors it.

### Primary

- **Ink** (`primary`, `ink`): text, and the fill of the one primary button on a screen. In dark the
  roles swap: paper is near-black and ink near-white.

### Secondary

- **Violet** (`violet`): the only accent. It marks where you are and what you chose
  (focus rings, the selected canvas node, checked controls, text selection, the caret) and a
  model's work. Lighter and calmer in dark (`violet-dark`).

### Tertiary

- **Link Blue** (`link`): links, and work in progress (`run`).

### Neutral

- **Paper** (`paper`): the page and cards.
- **Muted** (`muted`): hover fills, code blocks, secondary buttons.
- **Muted Ink** (`muted-foreground`): descriptions, captions, placeholders. Set to hold 4.5:1 on
  muted fills as well as paper.
- **Rule** (`rule`): hairlines, table rows, the navigation's edge.
- **Sheet** (`sheet`, `node-border`): the canvas ground and a node's edge.

### Status

- **Succeeded** (`ok`), **Waiting on a person** (`wait`), **Refused or failed** (`bad`),
  **Rolled back** (`undo`), **Idle** (`idle`), **Destructive action** (`destructive`).

### Named Rules

**The One Accent Rule.** Violet is never a large fill and never a status other than a model's
work. A primary button stays ink.

**The One Meaning Rule.** Each status colour means one thing. Green means succeeded and is never
decoration or brand. Amber means a person is being waited on and is never a category.

**The Contrast Rule.** Text holds 4.5:1 and a control's edge 3:1 on paper, card and muted fills, in
both themes. A new colour is checked on all three grounds before it is used.

## Typography

**Body Font:** Inter Variable (with ui-sans-serif, system-ui)
**Label/Mono Font:** IBM Plex Mono (with ui-monospace, SF Mono, Menlo)

**Character:** One sans family at a few weights does everything a person reads; the mono marks
what a machine issued. There is no display face.

### Hierarchy

- **Headline** (600, 1.5rem, 1.33): the page's title, once per page.
- **Title** (600, 15px, 1.3): section headings inside a page or panel. Sentence case.
- **Body** (400, 0.875rem, 1.43): running text, table cells, controls. 500 for a row's name.
  Descriptions step down to 0.75rem in Muted Ink.
- **Label** (500, 0.6875rem, 0.05em, uppercase): field, column and fact labels, and a canvas
  node's kind.
- **Mono** (400, 0.75rem): digests, ids, code, check results.

### Named Rules

**The Machine Voice Rule.** A digest, an id, code or JSON is always mono. Prose is never mono.

**The Tabular Rule.** Every figure in a table is tabular, so columns of counts and times align.

## Layout

A fixed navigation column (14rem, 12px padding, a hairline on its right) beside the page. The page
pads 24px and its content is left-aligned and capped: 64rem for lists, 56rem for a single change.
Sections stack with 24px between them; inside a section, 12px between groups and 8px or 4px between
a label and its field.

Navigation shows only the pages a person's scopes allow. Lists are tables. Facts about one thing
are a two-column definition list: a Label on the left, the value on the right. Forms sit in a card
and go from one column to three at 40rem. The agent canvas is a fixed 520px sheet with node
positions set by kind.

Sizes for type are in rem so they follow the reader's text size. Fields are 16px on touch screens.
A control smaller than 44px gets an invisible 44px target under a coarse pointer.

## Elevation & Depth

Nearly flat. Depth comes from tone first: paper, then a muted step, then a hairline. Shadows are
soft and reserved for things that sit above the page.

### Shadow Vocabulary

- **Card** (`0 0 0 1px` ink at 5%, `0 4px 6px -1px rgb(0 0 0 / 0.06)`,
  `0 2px 4px -2px rgb(0 0 0 / 0.06)`): a form or decision set apart on the page. In dark, only the
  1px ring at 10%.
- **Overlay** (`0 10px 24px -6px rgb(0 0 0 / 0.16)`, `0 4px 8px -4px rgb(0 0 0 / 0.1)`): menus,
  dialogs and sheets.
- **Node** (Tailwind `shadow-sm`): a card on the canvas.

### Named Rules

**The Tone First Rule.** Reach for a muted fill or a hairline before a shadow. A shadow means the
thing is above the page.

## Shapes

Round and soft. Every radius derives from one base (0.625rem). Buttons, badges and one-line fields
are fully round pills. Cards are very round (1.125rem) with no border; code blocks and canvas nodes
a step less (0.875rem); navigation items and small surfaces the base. Borders are 1px hairlines in
Rule, used for tables, the navigation edge, the canvas frame and outline buttons.

Focus is one ring everywhere: Violet, 2px outline offset 2px on links and raw buttons; on
fields and UI buttons, a violet edge with a 3px halo at 30%.

## Components

Quiet and exact: controls recede, and state is shown by tone and the one accent.

### Buttons

- **Shape:** pill (1.625rem radius), 36px high, 12px side padding; 24, 32 and 40px sizes.
- **Primary:** ink fill, near-white text; hover drops the fill to 80%. One per screen.
- **Outline:** paper with a hairline; hover fills muted.
- **Secondary:** muted fill. **Ghost:** no fill until hover. **Link:** Link Blue, underlined on
  hover.
- **Destructive:** destructive text on its own 10% tint, never a solid red.
- **Pressed / Focus / Disabled:** moves down 1px; violet edge and halo; 50% opacity.

### Badges

- **Style:** 20px pill, 0.75rem at 500. Ink fill by default; secondary, outline and destructive
  tint variants name a status in words.

### Cards / Containers

- **Corner Style:** 1.125rem.
- **Background:** paper (a step lighter than the page in dark).
- **Shadow Strategy:** the Card shadow; no border.
- **Internal Padding:** 20px.

### Inputs / Fields

- **Style:** pill, 36px, no visible border, a half-strength input fill. Textareas keep the same
  fill with a smaller radius.
- **Focus:** violet edge and 3px halo. The caret is violet.
- **Error / Disabled:** destructive edge and halo; 50% opacity.
- **Label:** above the field, body size, 4px gap.

### Navigation

- 14rem column. Tenant name (600) and the person's id (0.75rem, Muted Ink) at the top; sign out at
  the foot.
- Item: 16px icon and body-size label, 0.625rem radius, 6px by 8px padding; hover fills muted.
- Current page: a deeper fill, 500 and ink. Under forced colours it takes a hairline outline, so
  where you are never rests on weight alone.

### Tables

- Hairline rows, cells padded 6px by 8px, headers bottom-aligned, figures tabular. A row's first
  cell names the thing and links to it.

### Canvas Node

- 208px card on the sheet: 0.875rem radius, hairline, `shadow-sm`. A Label for its kind, a 500
  title, and up to two lines of detail in Muted Ink.
- Selected: violet edge with a 2px ring at 30%.

### Conversation

Composed from shadcn's AI Elements (Chat, Message, Tool, Confirmation, Suggestion, Prompt Input)
on the `packages/ui` primitives.

- **Person's turn:** a muted bubble on the right, 80% wide at most.
- **Agent's reply:** Markdown on the page itself, with no bubble.
- **Tool call:** one muted line: a wrench, the tool's name in mono, and its outcome. It opens to
  the call's input in a small code block. Running shimmers; blocked or failed is destructive red.
- **Call waiting for a person:** an outlined item with the tool's name, why it is waiting, and
  Deny (outline) beside Allow (ink).
- **Agent's question:** a muted item; its choices are small outline pills that wrap.
- **Message field:** a filled, rounded box with a round ink send button at its lower right. Enter
  sends; Shift+Enter adds a line.
- **Scrolling:** the view follows a reply while the reader stays at its end, and a round button
  returns there once they have scrolled away.

### Code Block

- Muted fill, 0.875rem radius, 16px padding, mono 0.75rem, capped at 480px high and scrolling.

## Do's and Don'ts

### Do:

- **Do** keep the primary button ink, and keep it to one per screen.
- **Do** use Violet only for focus, selection, the current choice and a model's work.
- **Do** set digests, ids, code and JSON in IBM Plex Mono.
- **Do** name a status in words beside its colour.
- **Do** give every animation a reduced-motion form that holds still.
- **Do** check a new colour for 4.5:1 text and 3:1 edges on paper, card and muted, in both themes.

### Don't:

- **Don't** use green for anything but succeeded, or amber for anything but waiting on a person.
- **Don't** fill a large area with Violet.
- **Don't** tint the greys.
- **Don't** use a solid red button; a destructive action is red text on its own tint.
- **Don't** add a border to a card, or a shadow to something that sits on the page.
- **Don't** let colour or weight alone carry state.

## Unused in theme.css

Nothing in `web/workbench` or `web/ui/src` references these. They are left out of the system
above and can be removed.

Written for another product:

- `--cat-trigger`, `--cat-commerce`, `--cat-control`, `--cat-content`: node categories.
- `--overlay-ink`, `--overlay-halo`, `--overlay-brand`: overlays over a customer's page.
- `double-rule`: the accounting rule under a total.
- `[data-readonly]` rules and the `rich-text` focus rule: an entry form's read-only fields.
- `shadow-float`, `--tabbar-h`: a phone's floating action and tab bar.
- `cw-confirm`: a confirm card's arrival.
- Comments that mention orders, the admin and the customer's page.

Fits this workbench but not used yet:

- `cw-pending`, `cw-refreshing`: slow-page and slow-query bars.
- `cw-shimmer`, `cw-prose`, `cw-scroll`, `cw-scroll-cue`: the assistant's text and its scroller.
- `cw-edge-live`: a live edge on the canvas.
- `--container-page`, `--container-measure`, `--tracking-title`.
