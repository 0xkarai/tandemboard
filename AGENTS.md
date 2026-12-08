# Contributing (for humans and agents)

- Python 3.12+, managed with `uv`: `uv sync`, `uv run pytest`, `uv run ruff format && uv run ruff check`.
- Style: single quotes, line length 120, type hints everywhere.
- `tandemboard/db.py` is the only place that touches SQLite; the CLI and the server call `Board`.
- User-facing strings are English and go through `tr()`; add the Russian translation to `tandemboard/i18n.py`
  (`tests/test_i18n.py` fails otherwise). The web UI keeps its own dictionary in `static/index.html`.
- The web UI is a single HTML file without a build step. Check it with `node --check` on the script and in a browser.
- Never test against your real board: set `TANDEM_HOME=/tmp/tandem-dev`.
- Keep the agent guide (`tandemboard/guide.md`, `guide.ru.md`) and the skill (`skills/tandem/SKILL.md`) in sync with
  CLI changes.

## Code map

| module | what lives there |
|---|---|
| `db.py` | `Board`: SQLite schema, migrations, tasks, epics, projects, settings, runs |
| `workflow.py` | columns (roles, links, agent jobs incl. custom steps), templates, setup presets, agent settings |
| `cli.py`, `cli_agents.py` | the `tandem` command; agent-related commands live in `cli_agents.py` |
| `server.py`, `static/index.html` | the web board (FastAPI + one HTML file) |
| `runner.py` | starts board sessions for column jobs, defers and finishes them, moves tasks on failure |
| `agents.py` | one adapter per agent CLI (Claude Code, Codex): argv, reading the result, resume command |
| `prompts.py` | the shared system prompt, job prompts, where a project's rules are found |
| `context.py` | the task brief (`tandem context`) and the short board digest for session start |
| `live.py` | readable view of session logs, `tandem run ID --follow`, opening a terminal window for it |
| `hooks.py` | Claude Code hooks: `session-start` (plugin) and `stop` (board sessions) |

The system prompt (`prompts.SYSTEM`) must stay the same for every session so Claude Code can cache it: put anything
that changes per task or per job into the job prompt.
