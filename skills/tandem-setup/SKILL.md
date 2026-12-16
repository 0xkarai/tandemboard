---
name: tandem-setup
description: Set up the Tandem task board with the user through a short conversation — how they work with tasks, what agents should do (prioritize the backlog, AI review of merge requests, fixing review comments, implementing tasks), and which repositories belong to which project. Use when the user says "set up tandem", "настрой tandem", "configure the board", runs /tandem-setup, or has just installed tandemboard.
---

# Set up Tandem board

Walk the user through the setup in a few short questions, then apply it with one command. Ask one question at a
time, offer the recommended answer first, and keep each question to one or two lines. Speak the user's language.

## 0. Check the tools

- `tandem --version`. If it is missing, tell the user to run `uv tool install git+https://github.com/0xkarai/tandemboard` (or
  `pipx install git+https://github.com/0xkarai/tandemboard`) and stop until they confirm.
- `claude --version`, `codex --version` and `kimi --version` tell whether agent features can work (pick the CLI
  with `--agent claude`, `--agent codex` or `--agent kimi`). If one is not found, ask whether the user starts it
  through an alias or from another folder: `type claude` in their shell shows what the alias runs. Pass that command
  with `--claude-command "~/.claude/local/claude"`, `--codex-command "npx @openai/codex"` or `--kimi-command CMD`
  (the board starts sessions without a shell, so it needs the real command, not the alias). If none is available,
  say that agent features will stay off and skip questions 2–6. Kimi Code cannot be limited to reading, so its AI
  reviews wait for the human's "allow anyway".

## 1. How do you work with tasks?

- **Simple**: To do → In progress → Done. If an agent does the work, a Review column comes before Done (only the human closes a task).
- **With review**: Backlog → To do → In progress → Review → Done, plus Blocked.
- **With an AI reviewer** (recommended with Claude Code): … → AI review ⇄ Rework → Human review → Done.

## 2–5. What should agents do? (yes/no each)

2. A "Prioritize" button that lets an agent order the backlog (recommended: yes).
3. Only for the AI reviewer mode: let an AI reviewer check merge requests (yes). It follows the project's own
   review rules (a skill like `/review-mr`, `.tandem/review.md` or `REVIEW.md`); without rules it writes
   `.tandem/review.md` first.
4. Only if 3 is yes: let an agent fix the review comments, push and send the task back to review (yes).
5. Let an agent implement tasks when they reach "In progress", unless they are assigned to the human
   (recommended: no for a start).

## 6. Where should agent sessions run? (only if 3, 4 or 5 is yes)

- **In the background** (default): the board shows the result, the log and a "Watch live" button.
- **In a terminal window**: the board opens a window with the agent at work; the human watches and can step in.
  Then ask which terminal on macOS: the one the board is started from (default), Terminal, iTerm, Warp or Ghostty.

## 7. Projects

Ask which repositories they want on the board. For each one, run in that directory
`tandem project link NAME` (several directories of one product: `tandem project link NAME DIR -c backend`,
`… -c frontend`). The current directory can be linked with `--link NAME` in the command below.

## Apply

```bash
tandem init --yes --mode simple|review|ai --[no-]prioritize --[no-]review --[no-]rework --[no-]work \
  [--agent claude|codex|kimi] [--claude-command CMD] [--codex-command CMD] [--kimi-command CMD] \
  [--sessions background|terminal] [--terminal auto|terminal|iterm|warp|ghostty] [--link NAME]
```

Show the user the printed columns, then tell them to open the board with `tandem serve`
(http://127.0.0.1:7777). Mention that every setting can be changed later in the board's Settings or with
`tandem init` again, and that project review rules can be set with `tandem project config rules.review /skill`.
`tandem init` sets the board columns, used by every project without columns of its own. If a project needs a
different flow, set it for that project only: `tandem workflow template simple -p NAME` (or Settings with the
project chosen on the board); `--all-projects` gives every project the same columns.

If more than one agent CLI is installed and AI review or implementing tasks is on, mention that each column can run
its own agent, e.g. Claude Code as the reviewer and Codex as the implementer:
`tandem workflow agent ai_review claude` and `tandem workflow agent in_progress codex` (`none` = back to the
project's agent; also in Settings → Columns). A task's own agent, chosen in the task panel, comes before the column's.
