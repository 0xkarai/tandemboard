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

- **Logo**: two interlocking T letters, one violet (`#5942c5`), one teal (`#42c5bd`): the human and the agent
  working in tandem. `tandemboard/static/logo.svg`; the PNG sizes (`logo-32/64/192/512.png`, iOS home screen icon)
  and the tab icon (`favicon.svg`, `favicon-32.png`) are rendered from it. It sits next to the name "Tandem" at the
  top of the left menu, on the onboarding start screen and at the top of the README.
- **Wordmark** "TANDEM" with an orbit and two sparkles, `docs/wordmark-{dark,light}.svg`: the README title and the
  social preview (`docs/social-preview.png`, 1280×640, to upload in the GitHub repository settings). Not used on
  the board.
- Calm and flat: soft cool greys, white cards with a hairline border and a faint shadow, one accent colour (violet)
  for focus, the selected menu item and the primary button. Colour beyond that is reserved for state.

### Colour

Cool grey base, a violet accent, colour only for state. The tokens are the `:root` blocks at the top of
`tandemboard/static/index.html`; the main ones:

| token          | light     | dark      | use                                         |
|----------------|-----------|-----------|---------------------------------------------|
| `--canvas`     | `#f4f6fb` | `#141621` | page behind the board                       |
| `--bg`         | `#ffffff` | `#202431` | menu, header, cards, panels                 |
| `--surface`    | `#f3f5fa` | `#2a3041` | columns, hover, inputs at rest              |
| `--line`       | `#dfe4ee` | `#343c50` | borders                                     |
| `--text`       | `#192136` | `#f3f5ff` | primary text                                |
| `--muted`      | `#606d83` | `#abb6cc` | secondary text                              |
| `--focus`      | `#5146d9` | `#b4adff` | focus ring, selected menu item, active tab  |
| `--tint`       | `#edecff` | `#34305b` | background of the selected item and counters|
| `--invert-bg`  | `#5549dc` | `#5549dc` | primary button (white text)                 |

State colours (`--t-*`, used through `--p-*`): queue = `--muted`, active `#2368bf` / `#82bbff`, review `#8752c2` /
`#d1a1ff`, rework `#b75417` / `#ffab79`, waiting/blocked `#bd323e` / `#ff8e96`, done `#16805a` / `#60d4aa`
(light / dark). They colour the role icon in each column head and session states; the live-session counter on
Agents is done green.

Epics and projects get a hue each (epics by number, projects by a hash of the name). A project shows it as the
fill of its square icon in the menu and the page heading; epic chips and badges use a pale fill of the hue with
text in a darker shade of it (`--hue-*`). State stays the loudest colour on the board.

Themes: light and dark, system by default, switched from the button at the bottom of the left menu.

### Type

System sans (`-apple-system, "Segoe UI", Roboto, Arial, sans-serif`) for everything; system mono only for commands
and code. Body 14 px, secondary 12–13 px, page heading 21 px, logo name 24 px. Weights 400 / 500–600 / 670–750.
Sentence case everywhere, no letter-spaced caps. No external fonts: the board works offline.

### Layout

```
┌──────────────┬───────────────────────────────────────────────────────────────────────┐
│ TT Tandem    │ ▣ shop                                    ⌕ Search  /     + Task       │
│              ├───────────────────────────────────────────────────────────────────────┤
│ ▦ Board      │ Kanban  List                           ☺ All assignees ▾   Filter ▾    │
│ ✉ Waiting  2 ├───────────────────────────────────────────────────────────────────────┤
│ ≡ Epics    4 │ ○ To do 3     + │ ◔ In progress 1 │ ◑ AI review 1 │ ↺ Rework 0 │ …     │
│ ⚙ Agents   1 │ ┌─────────────┐ │                 │               │            │       │
│──────────────│ │ [cover]     │ │                 │               │            │       │
│ Projects  3 ›│ │ Title       │ │                 │               │            │       │
│ ▣ shop       │ │ TAN-12 epic │ │                 │               │            │       │
│ ▣ api        │ └─────────────┘ │                 │               │            │       │
│──────────────│ + Add task      │                 │               │            │       │
│ Filter by    │                                                                       │
│ Claude Code •│                                                                       │
│ Codex        │                                                                       │
│──────────────│                                                                       │
│ ● ⚙ 🔔 ◐ RU  │                                                                       │
└──────────────┴───────────────────────────────────────────────────────────────────────┘
```

- **Left menu**: Board, Waiting for me, Epics and Agents (counter: sessions running now), then the projects
  and the agent filters (Claude Code, Codex; a dot marks an agent with a running session). At the bottom: live updates, Settings,
  notifications, theme and language.
- **Header**: the page heading (project icon and name), search (`/`), the primary action.
- **Toolbar**: the page's tabs (Kanban / List on the board, Running / History on Agents) and its filters
  (assignee, badge, epic, hide done).
- **Board**: columns with a role icon, name, count and an add button in the head and "Add task" at the bottom. A card
  shows the last attached image as its cover (Kanban only), the title, the key and its epic. List mode shows one
  row per task, without covers.
- **Agents**: Running lists the running sessions, then the queue; History lists finished sessions. Stop all and
  Clear live in the toolbar; each session opens its log and controls under the task title.
- **Narrow screens**: under 1150 px the menu becomes a drawer opened with the menu button; under 760 px columns
  snap to about 80% of the screen width; under 560 px the search moves to its own row and the assignee filter
  becomes an icon.

Radii: 8 px for inputs, buttons and menu items, 13 px for cards, 14 px for columns, 12 px for popovers, 18 px for
dialogs. Left-aligned text; columns at least 240 px wide, horizontal scroll beyond.

### Onboarding

Start screen with three ways: **in the browser** (recommended), **in Claude Code** (`/tandem-setup`),
**in Codex** (ask "set up tandem", skill `tandem-setup`). Browser steps, one question each, with a live column
preview: (1) how you work — simple / with review / with an AI reviewer; (2) what agents do — four plain-language
switches; (3) connect projects — the commands to copy; (4) ready. The full column editor moves to Settings →
Columns. `tandem init` asks the same questions in the terminal.
