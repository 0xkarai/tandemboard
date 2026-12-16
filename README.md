<p align="center"><img src="tandemboard/static/logo.svg" width="220" alt=""></p>

<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/wordmark-light.svg">
    <img alt="Tandem board" src="docs/wordmark-dark.svg" width="420">
  </picture>
</h1>

<p align="center"><b>A local kanban board for you and your coding agents.</b><br>
Claude Code, Codex and Kimi Code can pick up tasks as you move cards across the board.</p>

<p align="center"><a href="README.ru.md">Русская версия</a></p>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshot-light.png">
  <img alt="Tandem board: backlog, in progress, AI review, rework and human review columns" src="docs/screenshot.png">
</picture>

## Why Tandem

When an agent writes your code, the hard part is no longer typing. It is knowing what the agents are doing, giving
them the right context and keeping the last word. Tandem is the board for that.

- **You see the work, not the logs.** Agents move tasks, comment at milestones and attach reports, screenshots and
  merge request links through the `tandem` CLI. The board in your browser updates within seconds.
- **Written for humans.** Agents are told to name and describe tasks in plain words. Paths, commands and
  hypotheses go to a separate *notes* field that is collapsed on the board but feeds the next session.
- **Agents follow your process.** Pick or build your columns. When a card enters a column, Tandem can start
  an agent to implement it, run an AI review of the merge request, fix the review comments, or do a step you
  describe yourself ("run the tests", "update the docs", "check for secrets").
- **Context without copy-paste.** Every session starts with a brief of its task: description, notes, recent
  comments, what the reviewer said last time, earlier sessions, attachments and the other tasks of the epic.
- **Watch them work, or step in.** Sessions run in the background or in a terminal window you watch; any
  background session can be followed live in a terminal, and you get a notification when an agent hands you a task.
- **Your rules, not ours.** Reviewers and fixers follow the project's own rules: a skill like `/review-mr`,
  `REVIEW.md`, `.tandem/review.md`, or text you write in the settings. No rules yet? The agent drafts them from
  your repository first and tells you.
- **You keep the last word.** You decide when to merge and mark a task done. Set a limit on review rounds
  and step in when a task needs your attention.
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

Each project can have its own columns and links. In this example the reviewer posts findings on the merge
request and records a verdict in Tandem. An open finding, even a small one, sends the task to *Rework*.
The next review checks the fixes and earlier discussions. If the agent declines a suggestion you made, the
thread stays open for you.

Open **Waiting for me** to find questions, blocked tasks and requests for review across projects. The oldest
requests come first. Filter by project or reason, open a card and follow its merge request link. You can send
the task back or merge the change and move the card to *Done*.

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

Enable automatic sessions during setup or in **Settings → Agents**. Install and sign in to the agent CLI
you want to use. Move a card into the work column to start a session. Cards assigned to you stay with you.

Choose **Claude Code**, **Codex** or **Kimi Code**. Tandem checks the task first, then the column,
then the project and finally the board. The first setting wins. For example, set Codex as the
project default and choose Claude Code for AI review in **Settings → Columns**. A task with its own agent
uses it for both steps.

If the command is outside `PATH` or uses a wrapper, set it in **Settings → Agents** or use
`tandem init` with `--claude-command`, `--codex-command` or `--kimi-command`.

| job | starts when | what the agent does |
|---|---|---|
| **Prioritize** | you press the button on a queue column, with optional wishes ("bugs first") | orders the column and writes a one-line reason on every card |
| **Implement** | a task enters the work column (unless it is assigned to you) | posts a plan, works in its own git worktree and branch, opens a merge request, moves the task on |
| **AI review** | a task with a merge request enters the review column | reviews by the project's rules, posts threads in the MR, records *approve* or *changes* with a short summary |
| **Rework** | the review asked for changes | reads every thread, fixes or declines each with a reason, pushes, answers the threads, sends the task back to review |
| **Custom step** | a task enters a column you added ("Tests", "Docs", "Security") | follows your instructions for the step; may only check, or may change code; can send the task back |

### Permissions and limits

- Implementation, rework and steps allowed to edit code run in a separate git worktree. Reviewers are instructed
  to read and comment only. Check **Settings → Agents** or `tandem permissions` before starting a job.
- Codex has no command filter. For read-only jobs, supply a restricted reviewer token
  (`TANDEM_REVIEW_GH_TOKEN` or `TANDEM_REVIEW_GITLAB_TOKEN`) or explicitly accept the risk.
  See [permissions for Claude Code and Codex](docs/permissions.md).
- Kimi Code runs in print mode even in a terminal. It has no sandbox or command restrictions in this mode.
  Review, prioritization and read-only checks require your consent even with a reviewer token.
- After a week, Tandem removes a finished session's worktree if all changes are committed and pushed.
  This applies to worktrees Tandem creates for Codex and Kimi Code, as well as Claude Code's
  `.claude/worktrees/tandem-…` folders named after board sessions. The branch stays. You may lose the
  ability to resume a Claude Code session once its worktree is gone.
- A background Claude Code session cannot end silently: a stop hook reminds it to report to the board.
  If it still fails, the task comes to you with the reason and the command to open the session.
- Limits: parallel sessions, review rounds, and for Claude Code a budget and a number of turns per session.
- The board's instructions are the same for every session, so Claude Code caches them; what changes (the task
  brief) goes after them. Pick a model per job, e.g. a small one for prioritization and a strong one for review.
- Open a task to see its sessions and results. Costs and resume commands appear when available.
  `tandem runs -t 12` lists the sessions for task 12. A missing cost means the amount is unknown.

### Watching the agents

You choose where sessions run, for the whole board or per project, in the setup or in Settings → Agents:

| | in the background | in a terminal window |
|---|---|---|
| what you see | result, log and **Watch live** | live output from the agent CLI |
| stepping in | resume afterwards if available | talk to Claude Code or Codex during the session |
| limits | budget and turns for Claude Code | parallel sessions only |

- **Watch live** on any background session opens a terminal window that prints what the agent says and runs, and
  which steps failed; when the session ends, press Enter to continue it right there. The log in the browser shows
  the same and updates while the session runs (`tandem run ID --follow` in the terminal).
- In a terminal, Claude Code and Codex finish the job by moving the task or recording a verdict. The window
  stays open so you can keep talking. Closing it before the agent reports sends the task back to you.
- The terminal is the one the board was started from, or Terminal, iTerm, Warp, Ghostty, the path to any terminal
  app or program (`/Applications/kitty.app`, `/usr/bin/alacritty`), or your own command (Settings → Agents →
  Terminal). A terminal given by its path gets the command after `-e` (kitty, WezTerm and gnome-terminal their own
  way); if yours needs something else, use your own command with `{cmd}`.
- The bell at the bottom of the left menu turns on notifications for when an agent hands you a task: human review
  or blocked.
- **Agents** in the left menu shows sessions for the selected project. **Running** lists active sessions
  followed by the queue. **History** lists finished sessions. Expand a row to see its log and controls.
  **Clear** removes finished sessions from this project's history. They remain on their tasks.
- **Stop all** on the Agents page is the emergency brake. It shows how many sessions are running and queued, for the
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
- Switch between **Kanban** and **List** and filter by assignee. Use **Add task** in a column to create a card there.
- **Epics** group related tasks and show progress. Each project has a key, for example `TAN` in task `TAN-12`
  and epic `TAN-E3`. Commands such as `tandem context TAN-12` also accept the task's board-wide number,
  which can be different. Use `tandem project ls` to look up project keys.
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
| `TANDEM_CLAUDE_BIN`, `TANDEM_CODEX_BIN`, `TANDEM_KIMI_BIN` | `claude`, `codex`, `kimi` | agent binaries for board sessions (override the command from Settings → Agents) |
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
export TANDEM_HOME=/tmp/tandem-dev
uv sync --locked
uv run pytest -q
uv run ruff format --check
uv run ruff check
uv run mypy
uv run tandem serve --port 7790
```

`TANDEM_HOME` keeps your real board untouched while you develop.

See [AGENTS.md](AGENTS.md) for the code map and [docs/design.md](docs/design.md) for the design decisions.

## License

Copyright (C) 2026 Polina Krikova.

Tandem board is free software under the [GNU Affero General Public License v3.0 or later](LICENSE): use it, change
it and share it, including at work. If you change it and let others use it over a network, you must offer them the
source code of your version under the same license.
