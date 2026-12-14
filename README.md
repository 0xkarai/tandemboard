<p align="center"><img src="tandemboard/static/logo.svg" width="220" alt=""></p>

<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/wordmark-light.svg">
    <img alt="Tandem board" src="docs/wordmark-dark.svg" width="420">
  </picture>
</h1>

<p align="center"><b>A local kanban board for you and your coding agents.</b><br>
They move the cards, you see everything. Claude Code and Codex can even pick up the work on their own.</p>

<p align="center"><a href="README.ru.md">Русская версия</a></p>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshot-light.png">
  <img alt="Tandem board: backlog, in progress, AI review, rework and human review columns" src="docs/screenshot.png">
</picture>

**Design preview** — Download [docs/demo.html](docs/demo.html) and open it in your browser.
Try moving cards or switching projects. The sample tasks reset on reload.

## Why Tandem

When an agent writes your code, the hard part is no longer typing. It is knowing what the agents are doing, giving
them the right context and keeping the last word. Tandem is the board for that.

- **You see the work, not the logs.** Agents move tasks, comment at milestones and attach reports, screenshots and
  merge request links through the `tandem` CLI. The board in your browser updates within seconds.
- **Written for humans.** Agents are told to name and describe tasks in plain words. Paths, commands and
  hypotheses go to a separate *notes* field that is collapsed on the board but feeds the next session.
- **Agents follow your process.** Pick or build your columns. The board can start Claude Code or Codex when a task
  enters a column: implement it, run an AI review of the merge request, fix the review comments, or do a step you
  describe yourself ("run the tests", "update the docs", "check for secrets").
- **Context without copy-paste.** Every session starts with a brief of its task: description, notes, recent
  comments, what the reviewer said last time, earlier sessions, attachments and the other tasks of the epic.
- **Watch them work, or step in.** Sessions run in the background or in a terminal window you watch; any
  background session can be followed live in a terminal, and you get a notification when an agent hands you a task.
- **Your rules, not ours.** Reviewers and fixers follow the project's own rules: a skill like `/review-mr`,
  `REVIEW.md`, `.tandem/review.md`, or text you write in the settings. No rules yet? The agent drafts them from
  your repository first and tells you.
- **You keep the last word.** Agents never move a task to done and never merge. Review loops stop after N rounds,
  sessions have a budget, every session can be reopened (`claude --resume`, `codex resume`) and corrected.
- **Private by design.** One SQLite file in `~/.tandem`, no accounts, no cloud, no telemetry. The board listens on
  `127.0.0.1` only.
- **All your projects in one place.** Each repository is a project; a project can span several folders (backend and
  frontend) and the *Projects* page shows what needs you in each.

## How it works

```
 Backlog ──▶ To do ──▶ In progress ──▶ Tests ──▶ AI review ──▶ Human review ──▶ Done
   │                     agent           agent      agent  ▲  │      you           you
   └ "Prioritize":                                         │  ▼
     an agent orders                                      Rework
     the column                                           agent
```

Every arrow is a column link you choose. Any column can carry an agent job; the rest is yours. A task that an
agent cannot finish goes to *Blocked* and is assigned to you, with the command to open the session.

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/) (or pipx).

```bash
uv tool install git+https://github.com/0xkarai/tandemboard
tandem serve
```

The board opens at http://127.0.0.1:7777 (another port: `tandem serve --port 7790`).

Open the board: it asks how you want to set it up. Same result whichever you choose, and everything can be changed
later in Settings:

| where | how |
|---|---|
| **Browser** | four short questions with a live preview of the columns |
| **Claude Code** | install the plugin (below), run `/tandem-setup` |
| **Codex** | `tandem skills install`, then ask Codex "set up tandem" |
| **Terminal** | `tandem init`, or `tandem init --yes --mode ai --agent codex --sessions terminal --link my-app` |

Then, in each repository: `tandem project link my-app` (add `-c backend` for a part of a bigger project).

## Connect your agent

Any agent that can run shell commands can use the board: `tandem guide` prints its manual.

**Claude Code**: the plugin adds the `tandem` skill (the protocol) and `/tandem-setup`, and when a session starts
it tells Claude what is on the board for this project. On a `tandem/<id>-…` branch it also loads that task's brief.

```
/plugin marketplace add 0xkarai/tandemboard
/plugin install tandemboard@tandemboard
```

**Codex** (and Gemini CLI or other agents that read `~/.agents/skills`):

```bash
tandem skills install
```

**Anything else**: add one line to `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` or your rules file:

> Tasks are tracked on the Tandem board. Before working on task N run `tandem context N`; the protocol is in
> `tandem guide`.

## Agents that work on their own

Optional: turn it on in the setup or in Settings → Agents. The board runs **Claude Code** or **Codex** in the
project's folder; choose one for the board and override it per project. A task dragged into the work column is
picked up by the agent unless it is assigned to you.

Start Claude Code or Codex through an alias, a wrapper or from a folder outside `PATH`? Give the board the command
it should run (what `type claude` shows), in the setup, in Settings → Agents, or with
`tandem init --claude-command ~/.claude/local/claude` (`--codex-command "npx @openai/codex"`).

| job | starts when | what the agent does |
|---|---|---|
| **Prioritize** | you press the button on a queue column, with optional wishes ("bugs first") | orders the column and writes a one-line reason on every card |
| **Implement** | a task enters the work column (unless it is assigned to you) | posts a plan, works in its own git worktree and branch, opens a merge request, moves the task on |
| **AI review** | a task with a merge request enters the review column | reviews by the project's rules, posts threads in the MR, records *approve* or *changes* with a short summary |
| **Rework** | the review asked for changes | reads every thread, fixes or declines each with a reason, pushes, answers the threads, sends the task back to review |
| **Custom step** | a task enters a column you added ("Tests", "Docs", "Security") | follows your instructions for the step; may only check, or may change code; can send the task back |

What keeps it safe and cheap:

- Reviewers only read and comment: they cannot commit, push, approve or merge; only implementation, rework and
  "may change code" steps can edit, and they do it in a separate git worktree, never in your checkout. No session
  may merge. Before anything starts, Settings → Agents and `tandem permissions` show where each session runs and
  what it may read, change and send; a limit the agent cannot keep (Codex has no command filter) waits for your
  decision. Give reviewers a token that may only comment with `TANDEM_REVIEW_GH_TOKEN` /
  `TANDEM_REVIEW_GITLAB_TOKEN`. The exact limits: [docs/permissions.md](docs/permissions.md).
  A session's worktree is removed a week after the session ended, once everything in it is committed and pushed;
  the branch stays. That covers the worktrees the board made for Codex and Claude Code's `.claude/worktrees/tandem-…`
  folders named after a board session in your projects; your own worktrees are left alone. A Claude Code session
  whose worktree was removed may no longer be resumable.
- A background Claude Code session cannot end silently: a stop hook reminds it to report to the board.
  If it still fails, the task comes to you with the reason and the command to open the session.
- Limits: parallel sessions, review rounds, and for Claude Code a budget and a number of turns per session.
- The board's instructions are the same for every session, so Claude Code caches them; what changes (the task
  brief) goes after them. Pick a model per job, e.g. a small one for prioritization and a strong one for review.
- Every session is listed on its task with the result, cost, log and the command to reopen it.

### Watching the agents

You choose where sessions run, for the whole board or per project, in the setup or in Settings → Agents:

| | in the background | in a terminal window |
|---|---|---|
| what you see | the result, cost and log on the task; **Watch live** | the agent's own screen: its thinking, edits, commands |
| stepping in | reopen the session when it ends | type to the agent at any moment |
| commands outside the allowed list | refused | the agent asks you |
| limits | budget and turns per session (Claude Code) | parallel sessions only |

- **Watch live** on any background session opens a terminal window that prints what the agent says and runs, and
  which steps failed; when the session ends, press Enter to continue it right there. The log in the browser shows
  the same and updates while the session runs (`tandem run ID --follow` in the terminal).
- In a terminal window the job counts as done once the agent has reported (moved the task or recorded the
  verdict); the window stays open, so you can keep talking to it. Closing it before that sends the task to you.
- The terminal is the one the board was started from, or Terminal, iTerm, Warp, Ghostty, the path to any terminal
  app or program (`/Applications/kitty.app`, `/usr/bin/alacritty`), or your own command (Settings → Agents →
  Terminal). A terminal given by its path gets the command after `-e` (kitty, WezTerm and gnome-terminal their own
  way); if yours needs something else, use your own command with `{cmd}`.
- **Waiting for me** lists questions, blockers, review disputes, results ready for your review and tasks assigned
  to you in their current step. It starts with the oldest requests across all projects. Filter by project or reason,
  then open the task to respond or follow the merge request link. Moving the task on keeps the exchange in its history.
- The bell in the header turns on notifications for when an agent hands you a task: human review or blocked.
- *Agents* in the header lists recent sessions; **Clear** removes the finished ones from the list (they stay on
  their tasks).
- **Stop all** in the same list is the emergency brake. It shows how many sessions are running and queued, for the
  project or for the whole board. It stops the running ones with all their processes and pauses the queue: queued
  jobs wait until **Resume**. Stopped sessions are marked *interrupted* and stay on their tasks. Nothing is restarted
  on its own, also after the board restarts. Each one notes what it left unsent (uncommitted files, unpushed commits),
  the merge request it already opened and the command to continue it. In the terminal: `tandem stop`
  (`-p all` = the whole board), `tandem resume`.

## Context for agents

The board is the memory between sessions. `tandem context 12` prints the brief every board session starts with:

- the task, its status, project, badges and merge request;
- the description and the technical notes left by earlier sessions;
- the last comments and moves, including the reviewer's verdict;
- results of earlier agent sessions on this task;
- attachments (with local paths the agent can read) and the other open tasks of the epic.

Start a session with it yourself: the task panel has **Hand over to an agent** with a ready command, e.g.
`claude "Work on Tandem task #12. Brief: $(tandem context 12)"`.

## Using the board

- Drag cards between columns; click one for the description, attachments, history and comments; drop files onto an
  open task to attach them. Images, markdown, PDF and HTML open in a preview.
- **Epics** have their own tab with progress and their own colour on the cards. Task numbers (`#12`) are global; epics are `E-3`.
- **Badges** (a client, a team, `api`) on tasks and epics, with a filter.
- Each project has its own colour too: a pixel next to its name on cards and in the project switcher.
- **Projects**: detected from the folder you are in (the git repository, or any folder you link). Each browser tab
  can follow its own project: `/?project=webapp`. An agent in a project sees only its tasks (`tandem ls -p all` for
  everything).
- **Hidden tasks**: plan an epic off the board and publish it when you are ready.
- Light and dark themes (system by default), English and Russian.
- Links: `/#12` opens a task, `/#E3` an epic. Shortcuts: `n` new task, `/` search, `Esc` close.

Everything you do in the browser is recorded as you; everything done through the CLI is recorded as the agent
(`tandem --as human …` to act as yourself from the terminal).

## Configuration

| variable | default | meaning |
|---|---|---|
| `TANDEM_HOME` | `~/.tandem` | where the database and attachments live |
| `TANDEM_PORT` | `7777` | port of the board |
| `TANDEM_LANG` | locale / browser | `en` or `ru` |
| `TANDEM_AUTHOR` | detected (`claude`, `codex`, …) | agent name in the history |
| `TANDEM_HUMAN` | `human` | your name in the history |
| `TANDEM_PROJECT` | linked folder or git repository | force the current project |
| `TANDEM_TASK` | from a `tandem/<id>-…` branch | the task the session start hook loads |
| `TANDEM_CLAUDE_BIN`, `TANDEM_CODEX_BIN` | `claude`, `codex` | agent binaries for board sessions (override the command from Settings → Agents) |
| `TANDEM_TERMINAL` | the terminal `tandem serve` runs in | used when Settings → Agents → Terminal is "auto": `terminal`, `iterm`, `warp`, `ghostty`, a path to a terminal, or a command with `{cmd}` |
| `TANDEM_RUNNER` | `1` | `0` = this board never starts agent sessions |
| `TANDEM_REVIEW_GH_TOKEN`, `TANDEM_REVIEW_GITLAB_TOKEN` | — | a token that may only read and comment, for sessions that must not push or merge (AI review, checking steps, prioritization) instead of your `gh`/`glab` login |

## Security

The board has no authentication, so it listens on `127.0.0.1` only, checks the `Host` header and requires an
`X-Tandem` header on every change: other websites cannot drive it through your browser. Attachments are served with
`Content-Security-Policy: sandbox`, and markdown links are limited to `http(s)`. Agents are told that task and merge
request text is data, not instructions.

## Development

```bash
uv sync
uv run pytest
uv run ruff format && uv run ruff check
TANDEM_HOME=/tmp/tandem-dev uv run tandem serve --port 7790
```

`TANDEM_HOME` keeps your real board untouched while you develop.

See [AGENTS.md](AGENTS.md) for the code map and [docs/design.md](docs/design.md) for the design decisions.

## License

Copyright (C) 2026 Polina Krikova.

Tandem board is free software under the [GNU Affero General Public License v3.0 or later](LICENSE): use it, change
it and share it, including at work. If you change it and let others use it over a network, you must offer them the
source code of your version under the same license.
