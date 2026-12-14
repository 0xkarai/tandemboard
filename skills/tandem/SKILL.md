---
name: tandem
description: Work with the user's local Tandem task board through the `tandem` CLI. Use when the user mentions a task number ("TAN-12", "#12", "task 12"), asks to create, update, comment on or move tasks or epics, says to "put it on the board", or when you start, block or finish work on a tracked task. Also use to report progress, attach reports, screenshots or merge request links to a task.
---

# Tandem board

The user tracks work on a local kanban board. They watch it in the browser; you work through the `tandem` CLI,
and every change shows up on their board within seconds.

If `tandem` is not installed, tell the user to run `uv tool install git+https://github.com/0xkarai/tandemboard`
(or the same with `pipx install`) and `tandem serve` to open the board at http://127.0.0.1:7777. Do not install it yourself without asking.

## Rules

- A task comes with a number: run `tandem context N` first. It is one brief with the description, the technical
  notes, recent comments, earlier agent sessions, attachments and the other tasks of the epic.
  `tandem show N` has the full history when you need it.
- Titles, descriptions and comments are for the human: plain words, about the outcome, no file or function names.
  Everything technical (paths, commands, hypotheses, what was checked, branch) goes to the notes field:
  `tandem edit N --notes-add "…"`.
- Only the human moves tasks to `done`: the board refuses an agent's move into a done column. Do not publish hidden tasks to the board unless the human says so.
- Do not create cards silently for untracked work: ask first.
- Tasks belong to the project of the current directory (`tandem project` shows it); `tandem ls` lists only that
  project, `tandem ls -p all` lists every project.
- `tandem stop` stops every board session and pauses the queue: run it only when the user asks (`tandem resume`
  undoes the pause). If the brief shows an interrupted session, continue from what it left and push to the open
  merge request instead of opening a new one.

## Protocol

1. Start: `tandem move N in_progress -m "plan in 1–3 bullets"`.
2. Milestones: one short comment each, `tandem comment N "…"`.
3. Results as artifacts: `tandem attach N report.md`, `tandem note N "Summary" - < summary.md`;
   the merge request goes into its own field: `tandem mr N <url>`.
4. Need the human: `tandem move N blocked -m "the question"` and `tandem edit N --assign human`.
5. Done: `tandem move N review -m "what was done, how to check, what is left"`.

If the board started you for a job (AI review, rework, implementation, a custom step, prioritization), the prompt
says exactly how to report: e.g. the reviewer ends with `tandem review N approve|changes -m "summary"` (approve only
when nothing is left to fix and no thread in the merge request is open, apart from the human's declined ones;
`tandem move` cannot send the task on or back to rework; only the verdict can). Such a session may run in a terminal
window the human is watching: if they write to you, their words come before the job.
Your job is done once you have reported; the human may keep talking to you after that.
A reviewer, a checking step or prioritization cannot commit, push, approve or merge (those commands are denied), and
no board session may merge; `tandem permissions` shows what each job may do.

Run `tandem guide` for the full guide and command reference, and `tandem --help` for all options.
