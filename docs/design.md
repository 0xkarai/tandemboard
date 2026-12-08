# Tandem board — design

## What the product is

A local board one developer shares with their coding agents. The human opens it to answer three questions:
*what needs me right now*, *what are the agents doing*, *what is next*. Everything else is secondary.

## Research notes

Desk research over task trackers and developer tools (Linear, GitHub Projects, Trello, Jira, Plane, Height) and
setup flows of CLIs (Vercel, Supabase, `gh auth login`, `create-*` scaffolders), plus NN/g guidance on onboarding
and progressive disclosure. No user interviews yet: treat these as hypotheses to check.

1. **Setup questions beat configuration screens.** Trackers that ask "how does your team work?" and derive columns
   from the answer (Linear's team templates, GitHub Projects' templates, Trello's board templates) get people to a
   working board in one or two screens. Raw column editors are an advanced feature; Jira's workflow editor is the
   cautionary tale.
2. **One decision per step, recommended answer preselected.** CLI wizards (`gh auth login`, `create-*`) ask one
   question at a time with a default; people press Enter through most of them. Steps should be skippable and the
   result reversible.
3. **Developers want to set up where they already are.** For a tool driven by agents that is the agent's chat:
   "set up tandem" in Claude Code or Codex. The browser wizard and `tandem init` must produce the same result.
4. **Show the outcome while choosing.** A live preview of the columns removes the need to explain roles and links.
5. **Kanban stays readable up to ~7 columns.** Beyond that columns become narrow; scroll horizontally, keep a
   readable minimum width, and never shrink text.
6. **Cards are scanned by title.** Linear and Height keep cards to a title plus one quiet metadata row. Colour on a
   card is reserved for state that needs action; everything else is grey.
7. **Attention first.** The most useful summary is "waiting for you" (blocked, review), not totals.
8. **Agent activity must be visible but calm.** A running indicator in one place, details on the task, no toasts
   for routine events.
9. **Labels in sentence case.** All-caps section labels slow reading in Cyrillic and Latin alike.
10. **Two themes are expected, and system by default.** Developers switch with their OS; offer an explicit
    override.

## Decisions

### Identity

Two marks, both pixel-exact SVG traces of the source drawings (one rect per pixel, five greys):

- **Handshake** (human hand and robot hand), `tandemboard/static/logo.svg`, 64-cell grid. A picture, not a name:
  large at the top of the README, on the onboarding start screen and the social preview. Not in the board header.
  PNG sizes (iOS home screen icon) are rendered from it.
- **Wordmark** "TANDEM" with an orbit and two sparkles, `docs/wordmark-{dark,light}.svg`, 10 px cells of the source.
  The full mark is the README title and sits in the social preview (`docs/social-preview.png`, 1280×640, to upload
  in the GitHub repository settings). The board header uses the letters only (`tandemboard/static/wordmark.svg`,
  drawn as a CSS mask in `--text`, so it follows the theme): the orbit is a hairline and vanishes at 18 px.
- **Tab icon**: the T cut from the wordmark on a black tile (`favicon.svg`); the handshake does not read at 16 px.
- The one memorable element is the **pixel**: state is shown with small square pixels instead of round dots,
  progress is a row of square cells, a running agent is a blinking 2×2 pixel. Everything around it is quiet,
  monochrome and flat.

### Colour

Monochrome base, colour only for state.

| token          | dark      | light     | use                              |
|----------------|-----------|-----------|----------------------------------|
| `--bg`         | `#000000` | `#FFFFFF` | page                             |
| `--surface`    | `#141414` | `#F4F4F4` | columns, panels                  |
| `--raised`     | `#1E1E1E` | `#FFFFFF` | cards, inputs                    |
| `--line`       | `#2B2B2B` | `#E2E2E2` | borders                          |
| `--text`       | `#F2F2F2` | `#0A0A0A` | primary text                     |
| `--muted`      | `#8C8C8C` | `#6A6A6A` | secondary text                   |
| `--invert-bg`  | `#F2F2F2` | `#0A0A0A` | primary button (inverted)        |

Epics and projects get a hue each (epics by number, projects by a hash of the name), shown only as hairlines
and pixels: the left edge of a card and the pixel of its epic chip, the top edge of epic and project cards, the
project pixel next to its name. Never a fill: state stays the loudest colour on the board.

State pixels: queue `#8C8C8C`, active `#4C7DFF`, review `#9C6BFF`, rework `#E6A23C`, waiting/blocked `#E5484D`,
done `#3DB46D`. The primary action is inverted (white on black in dark, black on white in light), not coloured.

### Type

System sans (`-apple-system, "Segoe UI", Inter, Roboto, sans-serif`) for everything; system mono only for commands
and code. Scale: 12 / 13 / 14 / 16 / 20 / 28. Weights 400 / 500 / 650. Sentence case everywhere, no letter-spaced
caps. No external fonts: the board works offline.

### Layout

```
┌ ▣ tandem  [shop ▾]   Projects  Board  Epics        ⌕ search   ▪▪ 2 agents   ◐  ⚙  + Task ┐
├──────────────────────────────────────────────────────────────────────────────────────────┤
│ ▪ To do 3  ⋯Prioritize │ ▪ In progress 1 │ ▪ AI review 1 │ ▪ Rework 0 │ ▪ Human review │  │
│ ┌──────────────────┐  │                 │               │            │                │  │
│ │ Title, two lines │  │                 │               │            │                │  │
│ │ #12 · backend  ▫ │  │                 │               │            │                │  │
│ └──────────────────┘  │                 │               │            │                │  │
```

Radii: 4 px for pixels and chips, 8 px for cards, 12 px for panels and dialogs (hierarchy, not one radius).
Left-aligned text; columns min 260 px, horizontal scroll beyond.

### Onboarding

Start screen with three ways: **in the browser** (recommended), **in Claude Code** (`/tandem-setup`),
**in Codex** (ask "set up tandem", skill `tandem-setup`). Browser steps, one question each, with a live column
preview: (1) how you work — simple / with review / with an AI reviewer; (2) what agents do — four plain-language
switches; (3) connect projects — the commands to copy; (4) ready. The full column editor moves to Settings →
Columns. `tandem init` asks the same questions in the terminal.
