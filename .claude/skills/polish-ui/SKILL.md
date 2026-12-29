---
name: polish-ui
description: Audit and polish the Llama Server interface (llama_xui/static/index.html) without changing its identity. Use when asked to review, refine, clean up or fix the look of the app - spacing, alignment, borders, radius, shadows, icons, form controls, tables, dark mode - or after adding a new screen or component.
---

# Polish UI

Find visual problems you can prove, fix them at their owner, and check the result in the engine the app uses.
Keep the app's identity: neutral surfaces, cyan primary, pill controls, soft shadows, quiet uppercase card titles.

## The local system

One file owns the interface: `llama_xui/static/index.html` (tokens, styles, markup, script). No build step, no
framework, no dependencies; keep it that way. Tokens are the custom properties at the top of the stylesheet, defined
three times: light, dark by system preference, and dark by `data-theme`. Change all three together.

| Property | Contract |
| --- | --- |
| Card | radius 16, padding 20/24. The card owns the inset; its content adds none |
| Controls | 36px high including the border, pill; `--edge` border on fields, `--edge-btn` border + `--shadow-low` on buttons |
| Shell | 216px sidebar (icons only at 900px and below), sticky header with the server controls on every page |
| Setting row | `.set`: name and note on the left, control on the right; switches are `.sw`, choices are `.seg` |
| Gaps | 16 between cards, 12 from a card's header row to its content, 8 between controls |
| Table | first and last cells are flush with the card title; 24px between columns |
| Scrolling text | sits in a `.well`: own background, radius and padding, so clipped lines look deliberate |

## Workflow

1. **Look first.** Run `make shots` and open the images in `build/shots/`. They come from WebKitGTK. Do not judge
   form controls in Chromium: it hides WebKit's native select border, for one.
2. **Prove each finding.** Keep it only if you can name the *contract* it breaks (the table above, a rule below, or the
   same detail done two ways here), the *rule or markup* that causes it, and *one* correction. Drop matters of taste.
   A consistent choice is a preference, not a finding.
3. **Fix the owner.** Change the shared rule, not each symptom. Reuse a token before adding a value. Replace inline
   `style=` with a rule when you touch it.
4. **Verify.** Run `make shots` again and compare every page in both themes, plus `make shots ARGS="--width 760"`.
   Run `make test`. State what you could not check, such as hover and open menus.

A broken interaction outranks polish: fix keyboard access, focus and readable errors before shadows.
If the request is only to review, report findings and stop.

## Rules

**Concentric radius.** Outer radius = inner radius + padding + border. A 36px pill with 3px padding needs a 15px (or
full pill) child. Past 24px of padding, treat the layers as separate surfaces.

**One inset per edge.** Text in a card starts where the card title starts. Look for padding added twice, by a container
and by its cells, and for margins on the first item of a wrapping row (use `gap`).

**Empty elements take no space.** A spacer class on an element that can be empty needs `:empty { display:none }`.

**Borders for structure, shadows for depth.** Fields, dividers and cells use real borders. Raised surfaces use layered
transparent shadows, with a transparent border beneath so forced-colors mode still draws an edge.

**Native controls.** Set `appearance:none` and draw the whole control, chevron included. Leave room for the chevron and
let long values end in an ellipsis.

**Scroll areas.** Separate them from the row above, pad all four sides, and set `overscroll-behavior:contain` in dialogs
and menus.

**Optical alignment.** Nudge where geometry looks wrong: a play triangle moves about 1px toward its point; the icon side
of a text button takes about 2px less padding.

**Icons.** `currentColor`, one stroke style per surface, about 1.5px rendered beside regular text and 2px beside
medium. State changes color, not the asset.

**Hover means something.** Only highlight what can be clicked, and cover the whole target.

**Numbers and code.** Right-align and use tabular figures for numeric columns. Wrap commands with
`overflow-wrap:anywhere`, never `word-break:break-all`, which splits flags in half.

**Motion.** Name the transitioned properties, never `all`; honour `prefers-reduced-motion`.

## Reporting

| Severity | Location | Before | After | Why |
| --- | --- | --- | --- | --- |

`HIGH` blocks use, `MEDIUM` is a visible inconsistency, `LOW` is isolated polish. One row per root cause.

Adapted from two MIT-licensed skills; see [NOTICE.md](NOTICE.md).
