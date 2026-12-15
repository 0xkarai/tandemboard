# Tandem board: guide for AI agents

A task board shared by a human and an agent. The human watches it in the browser (http://127.0.0.1:7777),
the agent works through the `tandem` CLI. Everything the agent does shows up on the board within seconds.

## Columns

The columns are configured by the human, and each project can have its own (`tandem workflow` shows those of the
current project). The default board is below; a project can have other columns, e.g. *AI review* and *Rework*. Each column has a role and may link to the next column:
`tandem move N next` follows that link.


| status        | meaning                                                              |
|---------------|----------------------------------------------------------------------|
| `backlog`     | an idea, not planned yet                                             |
| `todo`        | ready to be picked up                                                |
| `in_progress` | the agent (or the human) is working on it right now                  |
| `review`      | work is finished and waits for the human to check it                 |
| `blocked`     | needs an answer or an action from the human; the question is in a comment |
| `done`        | accepted. **Only the human moves tasks to done**: the board refuses an agent's move, verdict or new task into a done column; leave the task in `review` for the human |

## How to name and describe tasks

**Titles and descriptions are read by the human, not by the agent.** Write them like a product manager: in plain
words, about the outcome and why it matters, without technical details. The human should understand the task
without opening the code.

- **Title**: what will change, in your own words, up to ~70 characters. No file, function, class or table names.
  - ✗ `Fix NoneType in suggest_lookup when q is empty`
  - ✓ `Search suggestions should not break on an empty query`
- **Description**: 2–5 short bullets: what the problem is or why this is needed, what counts as done,
  who or what is affected. No paths, code, SQL, stack traces, internal jargon or unexplained abbreviations.
  If a term is unavoidable, explain it in parentheses.
- **Comments and status-change notes** are for the human too: what was done and what comes next, in plain words.
  "Found the cause: suggestions failed when the search box was empty. Fixing it now" — not a log dump.
- The same goes for epics: the title is the goal ("Launch the new onboarding"), the description says why
  and when it counts as done.

**Everything technical goes to the `notes` field** ("Notes · for the agent" on the board, collapsed by default).
That is the place for files and functions, commands, hypotheses and what has been checked, links to logs, the branch
and worktree: everything needed to continue in the next session. Long reports, logs and diffs go in as artifacts.

- Before working on a task read both the description and the notes: `tandem show N` prints both.
- Add findings as you go: `tandem edit N --notes-add "…"` (append) or `--notes "…"` (replace).
- If the human wrote a technical description themselves, do not rewrite it unless asked.

## Projects

Every task and epic belongs to a project. The current project is detected from where you run `tandem`:
a directory linked with `tandem project link`, otherwise the name of the git repository (worktrees count as their
main repository). `tandem ls` and `tandem epic ls` show only the current project; `-p all` shows every project,
`-p NAME` another one. New tasks get the current project unless `-p` is given.

- A project can span several directories, each linked as a **component** (`backend`, `frontend`, …). Tasks you
  create in such a directory get that component; `tandem ls` still shows the whole project, `-c backend` only one
  part. A task that touches several parts gets no component (`-c ""`).
- Check where you are with `tandem project` before creating tasks in an unfamiliar directory.
- Do not link or rename projects on your own; the human decides how work is split.

## Epics

An epic (`TAN-E1`, `TAN-E2`, …) is a bigger goal that groups tasks. Tasks and epics are numbered inside their
project, after its key: `TAN-12` is task 12 of the project with the key `TAN` (`tandem project ls` shows the keys,
`tandem project config key TB` changes one). Every task also keeps its board number `#N`; commands accept both. Epics live on a separate tab of the board; an epic is either open or
closed, and its progress is computed from the statuses of its tasks.

- A new task towards a goal: `tandem add "…" --epic E-1`.
- An epic holds only tasks of its own project: a task added with `--epic` gets the epic's project, a task of
  another project cannot join it, and `tandem epic edit E-1 -p other` moves the epic together with its tasks.
- **Hidden tasks.** An epic can be prepared in advance: its tasks exist but stay off the board until the human says
  so (`tandem epic add "…" --hidden`). Every task created in such an epic is hidden too. A hidden task is still
  visible in its epic, by direct link and in `tandem ls` (marked `[hidden from the board]`).
- **Put hidden tasks on the board only when the human explicitly says so:** `tandem epic publish E-1` (all tasks of
  the epic) or `tandem unhide 12`. Do not publish on your own, even when you start working on a hidden task.
- Create and close epics when the human asks (`tandem epic close` once all tasks are accepted).

## Badges

Badges are free-form labels for tasks and epics: a client or team (`acme`), a topic (`search`, `billing`), and so on.
A task or epic can have any number of them; the badge filter on the board works for both tasks and epics. Epic
badges are not inherited by tasks, so give tasks their own. Case does not matter: `api` becomes the existing `API`.

- Use badges that already exist (`tandem tags`); create new ones only when the human asks.
- A task about a specific client gets the client badge right away: `tandem add "…" -t acme`.

## Sessions started by the board

The board can start agent sessions itself: an AI reviewer when a task with a merge request enters a review column,
a rework session when the review asks for changes, an implementation session for a task that enters a work column
(unless it is assigned to the human),
a custom step the human described (run the tests, update the docs, check security…), and a prioritization session
from the "Prioritize" button. The board starts Claude Code or Codex, whichever is chosen in the settings (a project
can override it). Such a session gets its job and the task brief in the first message.

Sessions run in the background or, if the human chose so, in a terminal window where they watch you work. In a
window the human may write to you mid-job: their words come before the job message. The job counts as done once
you have reported (moved the task or recorded the verdict); the window stays open and the human may keep talking.
Commands outside your allowed list are refused in the background and asked about in a window.
No board session may merge. A reviewer, a step that only checks and prioritization cannot commit, push, approve or
close the merge request either: those commands are denied, and a Codex reviewer works in a throwaway copy of the
project. `tandem permissions` shows what each job may read, change and send.

The rules for each job:

- AI reviewer: post findings as threads in the merge request, then record the verdict exactly once:
  `tandem review N approve -m "summary"` or `tandem review N changes -m "what must change"`. The board moves the task.
  Approve only when nothing is left to fix and no thread in the merge request is still open (resolve the ones that
  are done; then leave a summary comment in the MR saying all is good). A thread the human opened is resolved only
  when fixed: a declined one stays open for the human and is named in the summary. The human and the agents often
  post from one account: a thread is an agent's only if it clearly is (it matches an earlier AI finding from the
  brief or carries the findings' markers from the review rules); when unsure, treat it as the human's. Any other
  finding or open thread means `changes`. On GitHub, list threads with `gh api graphql`
  (`reviewThreads(first: 100) { nodes { id isResolved comments(first: 50) { nodes { author { login } body } } } }`)
  and resolve with the `resolveReviewThread` mutation (`threadId` = the thread `id`); on GitLab, `glab api` on
  `discussions` with `resolved=true`.
  `tandem move` cannot send the task on or back to rework; only the verdict can. If you are stuck, move it to the
  column the prompt names (or Blocked).
- Rework / implementation: finish with `tandem move N next -m "…"`; if stuck, move to the column the prompt names.
- Custom step: do what the step's instructions say; finish with `tandem move N next -m "…"`, or, when the step can
  send work back, with `tandem review N approve|changes -m "…"`.
- A Claude Code session the board started in the background cannot stop before it reports: a stop hook reminds it
  (twice at most).
- Prioritization: `tandem rank <ids in order>` and `tandem why <id> "reason"` for each task; change nothing else.
- `tandem runs` lists sessions; `tandem run ID` shows the result and the command to open the session;
  `tandem run ID --follow` prints the session live and then offers to continue it.
- `tandem stop` (the human's emergency brake; `-p all` = the whole board) stops every running session of the project
  with its processes and pauses the queue; `tandem resume` lets it go on. Stopped sessions are marked *interrupted*
  and never restarted on their own. A session that continues an interrupted one finds in the brief where the earlier
  session left unsent changes and which merge request is already open: push to its branch, do not open another.
  Run `tandem stop` only when the human asks.

## Working protocol

1. **Picked up a task**: read `tandem context N` (one brief: description, notes, recent comments, earlier agent
   sessions, attachments, other tasks of the epic; `tandem show N` has the full history), then
   `tandem move N in_progress -m "plan in 1–3 bullets, in plain words"`.
2. **Along the way**: short comments at meaningful steps (found the cause, changed the approach, got stuck).
   No spam: one comment per milestone, not per command.
3. **Results go in as artifacts**, not as a wall of text in a comment: reports, diffs, logs, screenshots.
   **The merge request goes into its own field** as soon as it is open: `tandem mr N <url>`. There is one field;
   if the MR is recreated, calling `tandem mr` again replaces the link. Extra MRs (e.g. in another repository)
   go in with `tandem link`.
4. **Need the human**: `tandem move N blocked -m "a specific question / what needs to be done"` and
   `tandem edit N --assign human`.
5. **Finished**: `tandem move N review -m "what was done, how to check it, what is left"`.

Comments and descriptions are markdown. `#12` in text becomes a link to task 12.

## Commands

```bash
tandem ls                       # open tasks of the current project; -p all = every project; -a = with done
tandem ls --mine                # assigned to the agent
tandem show 12                  # description, notes, artifacts, full history (--json for machines)
tandem context 12               # the brief agents get: description, notes, recent comments, earlier sessions
tandem add "Title" -d "description for the human" --notes "technical notes" --assign agent
                                # project = name of the current git repository unless -p is given
tandem edit 12 --notes-add "Cause is in suggest_lookup(), q=None; checked on staging"   # append to notes
tandem edit 12 --notes - < context.md                   # replace notes from stdin
tandem move 12 in_progress -m "Taking it: reproduce first, then fix"
tandem comment 12 "The cause is a cache race, see the report"
tandem comment 12 - < notes.md  # long text from stdin
tandem attach 12 report.md screenshot.png               # files are copied into the board storage
tandem mr 12 https://github.com/org/repo/pull/42        # the task's MR / PR; none = unlink
tandem link 12 https://grafana.example.com/d/abc -n "Dashboard"   # other links go in as artifacts
tandem note 12 "Benchmark summary" - < summary.md       # text artifact without a file
tandem edit 12 --assign human   # also --title, --desc, -p
tandem edit 12 --agent codex    # sessions of this task run in Codex (claude | codex | kimi; none = the column's or the project's agent)
tandem cat 7                    # content of artifact @7

tandem tag 12 -a api            # add a badge; -r api removes it; several tasks at once: tandem tag 3 4 5 -a api
tandem tags                     # all badges with task counts
tandem ls -t api                # tasks with a badge
tandem epic tag E-1 -a api      # epic badges (-r removes); tandem epic ls -t api; tandem epic add … -t api

tandem epic ls                  # open epics with progress (-a = with closed)
tandem epic show E-1            # an epic and its tasks by status
tandem epic add "Launch the new onboarding" -d "what is included, when it is done"
tandem add "Welcome email" --epic E-1
tandem edit 12 --epic E-2       # move; --epic none removes it from the epic
tandem ls --epic E-1            # tasks of an epic; --epic none = tasks without an epic
tandem epic edit E-1 --title … --desc … --notes-add …
tandem epic close E-1           # reopen; rm deletes the epic (tasks stay and return to the board)
tandem epic add "…" --hidden    # an epic whose tasks stay off the board
tandem epic publish E-1         # show all tasks of the epic (only when the human says so); hide = hide again
tandem hide 12 13 / tandem unhide 12   # hide or show single tasks; tandem add "…" --hidden / --visible

tandem project                  # current project and how it was detected
tandem projects                 # all projects with open tasks and linked directories
tandem project link webapp ~/code/webapp     # link a directory (and everything under it) to a project
tandem project link shop ~/code/shop-api -c backend   # several directories, one project, split into components
tandem project link shop ~/code/shop-web -c frontend
tandem ls -c backend            # only one component; tandem add "…" -c frontend; tandem edit 12 -c none
tandem project unlink ~/code/webapp
tandem project config rules.review /review-mr   # how the AI reviewer works in this project (skill, path or text)

tandem workflow                 # columns of this project, roles and links; tandem workflow template ai_review
                                # (this project only; -p all: the board columns; --all-projects: every project)
tandem workflow agent ai_review codex   # the column's job runs in Codex (claude | codex | kimi; none = the project's)
tandem move 12 next             # follow the column's link
tandem rank 7 3 12              # put tasks on top of their column in this order; tandem why 7 "reason"
tandem review 12 approve -m "…" # AI review verdict (changes = send to rework)
tandem prioritize -m "bugs first"   # ask an agent to order the backlog (needs tandem serve)
tandem job 12                   # start the agent job of the task's column now
tandem runs / tandem run 5      # agent sessions; tandem run 5 --log / --follow / --cancel
tandem permissions              # what each job's session may read, change and send (-p all: the board)
tandem stop / tandem resume     # stop all sessions and pause the queue (-p all = the whole board)
tandem project rename old-name new-name      # also merges into an existing project
```

A task number can be written as `TAN-12`, `#55` or `55` (the board number); an epic number as `TAN-E1`, or by
its board number `E-1`, `E1`, `1`.

Status aliases: `wip`/`doing`/`progress` → `in_progress`, `closed` → `done`.
The agent's name in the history comes from `TANDEM_AUTHOR` or is detected automatically (claude, codex, gemini, …).
