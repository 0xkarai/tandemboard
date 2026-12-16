# Changelog

## 0.1.0 — unreleased

First public release.

- Kanban board in the browser: six statuses, drag and drop, live updates, dark mode.
- Waiting for me shows current requests across projects, oldest first, with project and reason filters,
  links to tasks and merge requests, and the time of each handover.
- `tandem` CLI for agents: tasks, comments, files, links, text artifacts, merge request field, notes for the agent.
- Epics with progress and their own numbering; tasks that stay off the board until published.
- Tasks and epics are numbered inside their project after a Jira-like key (`TAN-12`, `TAN-E3`); the key is made
  from the project name and can be changed (`tandem project config key TB`, or in the project's agent rules on the
  board). Commands take both `TAN-12` and the board number `#55`.
- Badges on tasks and epics with a shared filter.
- Projects: a Projects page, per-tab project scope in the URL, directories linked to projects
  (`tandem project link`), `tandem ls` scoped to the current project.
- Components: several directories in one project (`-c backend`, `-c frontend`), shown as parts of the project.
- Configurable columns with roles and links, onboarding wizard, order inside columns.
- Each project can have its own columns (its own flow). Settings and `tandem workflow` change the columns of the
  chosen project only; the board columns are used by projects without their own, and "Apply to all projects"
  (`--all-projects`) gives every project the same columns. A task moved to another project lands in a column of
  that project's flow.
- Agent sessions started by the board (Claude Code): backlog prioritization, AI reviewer, rework loop with a round
  limit, implementation; per-project rules, limits, session log and resume command.
- The AI reviewer approves only when nothing is left to fix: any finding, however small, sends the task to rework,
  so Human review gets tasks without open remarks. It approves only when no thread in the merge request is left
  open (its own, earlier ones or the human's) and leaves a summary comment in the merge request saying all is good.
  It resolves the human's threads only when they are fixed: a declined one stays open for the human. When it cannot
  tell the human's thread from an agent's (they often share one account), it treats it as the human's. An agent cannot
  skip the verdict with `tandem move`: it has to use `tandem review`.
- The board rejects requests from other origins (Host check and a required `X-Tandem` header).
- New look: a logo of two interlocking T letters (violet and teal), light and dark themes (system by default)
  with a violet accent. A left menu holds Board, Waiting for me, Epics and Agents, the projects and filters by
  agent (Claude Code, Codex); on narrow screens it opens as a drawer. The board has Kanban and List modes, an
  assignee filter, "Add task" in every column, and a card shows the last attached image as its cover.
- Simpler onboarding in four short steps, or from Claude Code (`/tandem-setup`), Codex (skill `tandem-setup`) or
  the terminal (`tandem init`).
- **Agents** in the left menu, under Epics, counts the sessions running now and opens a page with two tabs:
  Running (running sessions, then the queue) and History (finished ones). Each session opens its log and controls
  under the task title. Agents shows the sessions of the chosen project; Clear removes only that project's
  finished sessions. Sessions follow a renamed project, and a task moved to another project takes its sessions
  along: a queued one starts in the new project's folder with that project's agent settings.
- **Stop all** (on the Agents page, `tandem stop`, `tandem resume`): shows how many sessions are running and
  queued, for the project or the whole board. It stops the running ones with their child processes and pauses the
  queue. Stopped sessions are marked *interrupted*, keep their task where it is and are never restarted on their own,
  also after a crash or a restart. Each notes its uncommitted files, unpushed commits, the open merge request and how
  to continue it. A new implementation session pushes to the existing merge request instead of opening another.
- Runner errors are no longer silent: they go to `runner.log` in the board folder and to the `tandem serve`
  console; a run that breaks the runner is marked failed and its task goes back to the human, the others go on.
- The board database keeps its schema version and is updated by numbered steps, once, instead of re-checking
  its tables on every command; boards from earlier builds are brought up to date. A board written by a newer
  tandemboard is refused with a clear error instead of being changed.
- Codex support: the board starts Claude Code or Codex (`codex exec`), chosen for the board and per project;
  Codex sessions get their own git worktree; `tandem skills install` sets up the skills for Codex.
- Old session worktrees are removed a week after the session ended when everything in them is committed and pushed:
  the ones the board made for Codex (`~/.tandem/worktrees`) and Claude Code's own in each linked project's
  `.claude/worktrees` (only `tandem-…` folders named after a board session; your own worktrees there are left
  alone). Removal never forces and the branch stays. A Codex session can still be resumed from the repository; a
  Claude Code session may not be, since Claude Code keeps its sessions per folder. Starting a session is split into
  steps (settings, job, environment, the agent's own preparation, start), and what differs between Claude Code and Codex lives in their adapters (`agents.Adapter`).
- A task can name its own agent (Claude Code or Codex) in the task panel, the new task form or with
  `tandem add/edit --agent codex`; its sessions run there instead of the project's or the board's agent.
  Settings → Agents and `tandem permissions` also list the jobs of the agents tasks picked, with their limits.
  Model settings made for another agent are skipped for such a task: it runs with its agent's default model.
- Each column with an agent job can name its own agent (Settings → Columns, or
  `tandem workflow agent ai_review codex`): e.g. Claude Code reviews while Codex implements. The order is the
  task's agent, then the column's, then the project's and the board's. The column header shows the agent.
- Kimi Code (`kimi -p --output-format stream-json`) as a third agent CLI, for the board, a project, a column or a
  task. It has no sandbox or command rules in print mode, so it works in a board worktree or a throwaway copy and
  its read-only jobs (review, checks, prioritization) wait for the human's consent (`kimi_unlimited`).
- Your own command for Claude Code or Codex (an alias, a wrapper, a path outside `PATH`): set it in the onboarding,
  in Settings → Agents (checked as you type) or with `tandem init --claude-command / --codex-command`; the board
  starts, checks and reopens sessions with it.
- Custom agent steps: any column can run an agent with your own instructions (a skill, a file or text), read-only
  or allowed to change code, and can send the task back.
- Task brief for agents (`tandem context N`): every board session starts with it; "Hand over to an agent" in the
  task panel gives a ready command.
- Claude Code: the plugin's session start hook tells Claude what is on the board for the project; board sessions
  cannot stop before reporting (stop hook); one shared system prompt so it stays cached; model per job, max turns.
- Watch a board session live: "Watch live" opens a terminal window (Terminal, iTerm, Warp, Ghostty, Linux terminals,
  `TANDEM_TERMINAL`) running `tandem run ID --follow`, which prints what the agent says and runs and then offers to
  continue the session; the log in the browser is readable and updates while the session runs.
- Sessions in a terminal window: a setting (board, project, onboarding, `tandem init --sessions terminal`) makes the
  board open each session as an interactive Claude Code or Codex screen; you watch it and can step in. The stop hook
  (Claude) or `notify` (Codex) marks the job done once the agent reported; the window stays open. Default terminal
  in the settings: the one the board runs in, Terminal, iTerm, Warp, Ghostty, the path to any terminal app or
  program (`/Applications/kitty.app`, `~/bin/wezterm`) or your own command.
- Browser notifications when an agent hands you a task (human review, blocked), switched with the bell.
- "Clear" in the agent sessions list; cleared sessions stay on their tasks.
- The Agents list has two tabs: Running shows only working sessions, History the finished ones (with Clear);
  a session moves to History when its agent finishes.
- Stop a queued or running agent session from the agent sessions list in the header, not only from its task.
- Epics and projects have their own colours on cards, chips and the project switcher.
- A task dragged into the work column starts the agent unless it is assigned to you; assigning a task in that column
  to the agent starts it too.
- Fix: a task could be put into an epic of another project. An epic now holds only tasks of its own project (CLI,
  API and board); `tandem add --epic` without `-p` takes the epic's project; moving an epic to another project
  moves its tasks along, with new numbers.
- What agent sessions may do, before they start: Settings → Agents and `tandem permissions` show for every job where
  it runs and what it may read, change and send, with the limits that are not hard (docs/permissions.md). No board
  session may merge; reviewers, checking steps and prioritization cannot commit, push, approve or close the merge
  request (Claude Code deny rules). A Codex reviewer works in a throwaway copy it cannot commit from; since Codex
  cannot filter commands, such a session waits for the human's decision (a reviewer token, Claude Code, or "Allow
  anyway"). `TANDEM_REVIEW_GH_TOKEN` / `TANDEM_REVIEW_GITLAB_TOKEN` give these sessions a token that may only
  comment instead of the human's login. Codex worktrees get the project's uncommitted `.tandem/*.md` rules.
- Fix: AI reviewers could not write `.tandem/review.md` or run compound read-only commands (`git grep … && …`).
- Fix: the next agent job was sometimes not started when an agent moved its task just before its process ended.
- Fix: checking whether an agent session still runs no longer stops it on Windows; "Stop" ends the session with the
  processes it started on every OS (an agent that ignores it is killed after 5 seconds), and a session stopped from
  the board is finished once, not twice.
- English and Russian (`TANDEM_LANG`), `tandem guide` with the working protocol for agents.
- Claude Code plugin with a skill; the same skill works for Codex and Gemini CLI.
- The agent's name is detected from the environment (Claude Code, Codex, Gemini CLI, Cursor).
- Fix: a terminal window that fails to open (a terminal program that cannot start, a missing program in a
  `{cmd}` setting) is reported at once, and the session runs in the background instead of waiting two minutes. On
  Windows the session command reaches the new window whole (cmd.exe quoting), also through a `{cmd}` setting.
- Fix: the task detail shows the full prioritizer note ("Why here"); the card keeps the short two-line version.
- Fix: an agent could close a task, e.g. with `tandem move ID next` from Human review after an AI approval. Only
  the human moves a task into a done column now (in the browser or with `tandem --as human`); an agent's attempt is
  refused with an explanation, also when moving a task or its epic to another project would land the task in a
  done column there. An agent step in the column settings cannot lead straight to a done column, and
  simple mode with an agent doing the work gets a Review column before Done.
