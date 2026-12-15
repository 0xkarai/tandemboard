# Contributing (for humans and agents)

- Python 3.12+, managed with `uv`: `uv sync`, `uv run pytest`, `uv run ruff format && uv run ruff check`, `uv run mypy`
  (strict; CI runs it).
- Style: single quotes, line length 120, type hints everywhere.
- `tandemboard/db.py` is the only place that touches SQLite; the CLI and the server call `Board`.
- User-facing strings are English and go through `tr()`; add the Russian translation to `tandemboard/i18n.py`
  (`tests/test_i18n.py` fails otherwise). The web UI keeps its own dictionary in `static/index.html`.
- The web UI is a single HTML file without a build step. Check it with `node --check` on the script and in a browser.
- Never test against your real board: set `TANDEM_HOME=/tmp/tandem-dev`.
- Schema changes: append a function to `MIGRATIONS` in `db.py` (it gets the next `user_version`); never edit one
  that has shipped. Test the upgrade from `tests/fixtures/board-0.1.0.sql`.
- Keep the agent guide (`tandemboard/guide.md`, `guide.ru.md`) and the skill (`skills/tandem/SKILL.md`) in sync with
  CLI changes.

## Code map

| module | what lives there |
|---|---|
| `db.py` | `Board`: SQLite schema, migrations, tasks, epics, projects, settings, runs |
| `models.py` | typed shapes of tasks, runs, columns and settings (`TypedDict`s; plain dicts at run time) |
| `workflow.py` | columns (roles, links, agent jobs incl. custom steps), templates, setup presets, agent settings |
| `cli.py`, `cli_agents.py` | the `tandem` command; agent-related commands live in `cli_agents.py` |
| `server.py`, `static/index.html` | the web board (FastAPI + one HTML file) |
| `runner.py` | starts board sessions for column jobs, defers and finishes them, moves tasks on failure; `start_job` and `queue_prioritize` are what the CLI and the server call |
| `gitutil.py` | git questions about a directory and which project it belongs to (`detect`), for the CLI and the hooks |
| `agents.py` | one adapter per agent CLI (Claude Code, Codex, Kimi Code) behind `Adapter`: session id, preparing the job (hooks, worktree), argv, reading the result, resume command |
| `worktrees.py` | git worktrees the board makes for sessions: create, what was left unsent, remove clean old ones |
| `permissions.py` | what each job may read, change and send (Settings, `tandem permissions`), limits needing a decision |
| `prompts.py` | the shared system prompt, job prompts, where a project's rules are found |
| `context.py` | the task brief (`tandem context`) and the short board digest for session start |
| `attach.py` | `tandem run ID --attach`: an interactive session in the terminal window the runner opened |
| `live.py` | readable view of session logs, `tandem run ID --follow` |
| `terminal/` | opening a terminal window: `macos.py`, `linux.py`, `windows.py`, shared `posix.py`, `common.py` |
| `hooks.py` | hooks: `session-start` (plugin), `stop` (Claude board sessions), `codex-turn` (Codex `notify`) |

How a board session starts: `Runner.start_run` resolves the settings (`resolve_settings`), builds the job
(`build_job`), lets the adapter prepare it (`Adapter.prepare`), builds the environment (`build_env`) and starts it
(`spawn` or `start_in_terminal`). A new agent CLI is one more adapter in `agents.ADAPTERS`; the runner has no
per-CLI branches.

How a board session runs:

- **Background** (`agent.sessions = background`): the runner starts `claude -p … --output-format stream-json` or
  `codex exec --json` with the log in `~/.tandem/runs/<id>.log`, polls the process and reads the result from the log.
  The stop hook blocks a Claude session that has not reported yet.
- **Terminal window** (`sessions = terminal`, board or project): the runner writes the command line to
  `runs/<id>.launch.json` and opens a terminal (`terminal.open_window`, one module per OS: `macos` drives Terminal,
  iTerm, Ghostty (1.3+) via AppleScript and Warp via a launch configuration, `linux` the installed emulators,
  `windows` a new console; each also takes a path to a terminal app or program, or a command with `{cmd}`) running
  `tandem run ID --attach`. A launcher that fails within a moment counts as not opened at once (the session runs in
  the background instead). That process starts the interactive agent and records its pid; the
  stop hook (Claude) or `codex-turn` (Codex) marks the run done once the task has left the column, and the runner
  fails runs whose window closed before that, or never opened.
- `tandem run ID --follow` and the log in the browser read the run log, or the Claude transcript of a terminal
  session (`~/.claude/projects/*/<session id>.jsonl`), through `live.pretty`.

The system prompt (`prompts.SYSTEM`) must stay the same for every session so Claude Code can cache it: put anything
that changes per task or per job into the job prompt.
