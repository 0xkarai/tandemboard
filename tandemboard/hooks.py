"""Claude Code hooks served by `tandem hook <event>`.

- `session-start` (installed by the plugin): when the human opens Claude Code in a linked project, the session
  starts knowing what is on the board for it; on a `tandem/<id>-…` branch it also gets the brief of that task.
- `stop` (passed by the runner to every board session): a session the board started may not stop before it has
  reported to the board. It is blocked twice at most, then the runner's usual failure handling takes over.

Both read the hook's JSON on stdin and print JSON or nothing. They never fail loudly: a broken hook must not get in
the way of the agent, so every error ends in "say nothing".
"""

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from tandemboard.agents import Claude
from tandemboard.config import home
from tandemboard.context import board_digest, task_brief
from tandemboard.db import Board, NotFoundError
from tandemboard.gitutil import branch, detect
from tandemboard.models import Run, Task
from tandemboard.runner import finish_terminal

MAX_CONTEXT = 9000  # Claude Code keeps up to 10,000 characters of hook context inline
MAX_STOP_BLOCKS = 2
BRANCH_TASK = re.compile(r'(?:^|[/-])tandem[-/](\d+)(?:\D|$)')  # tandem/12-x, worktree-tandem-12-work-3


def read_input() -> dict[str, Any]:
    try:
        data = json.loads(sys.stdin.read() or '{}')
    except (json.JSONDecodeError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def project_of(board: Board, cwd: Path) -> str:
    return detect(board, cwd)['project']


def task_of(cwd: Path) -> int | None:
    if env := os.environ.get('TANDEM_TASK', '').lstrip('#'):
        return int(env) if env.isdigit() else None
    match = BRANCH_TASK.search(branch(cwd))
    return int(match[1]) if match else None


def session_start() -> dict[str, Any] | None:
    data = read_input()
    if os.environ.get('TANDEM_RUN_ID') or not (home() / 'board.db').exists():
        return None  # board sessions get the brief in the prompt; no board yet = nothing to say
    cwd = Path(data.get('cwd') or os.getcwd())
    board = Board()
    project = project_of(board, cwd)
    parts = [board_digest(board, project)] if project else []
    if (tid := task_of(cwd)) is not None:
        try:
            parts.append(f'This branch belongs to Tandem task #{tid}. Its brief:\n\n' + task_brief(board, tid))
        except NotFoundError:
            pass
    text = '\n\n'.join(p for p in parts if p)
    if not text:
        return None
    return {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': text[:MAX_CONTEXT]}}


def board_run() -> tuple[Board, Run, Task | None] | None:
    run_id = os.environ.get('TANDEM_RUN_ID', '')
    if not run_id.isdigit():
        return None
    board = Board()
    try:
        run = board.get_run(int(run_id))
        task = board.get_task(run['task_id']) if run['task_id'] else None
    except NotFoundError:
        return None
    return board, run, task


def turn_ended(board: Board, run: Run, task: Task | None, last: str) -> None:
    """A session in a terminal window finished a turn: once the agent has reported, its job is done.
    The window stays open for the human; the next job of the task can start."""
    if run['mode'] == 'terminal' and run['status'] == 'running' and task and task['status'] != run['column_id']:
        finish_terminal(board, run, None, last)


def stop() -> dict[str, Any] | None:
    data = read_input()
    found = board_run()
    if found is None:
        return None
    board, run, task = found
    if run['status'] not in ('queued', 'running'):
        return None  # stopped or finished from the board: nothing to hold the agent for
    if run['mode'] == 'terminal':  # the human is watching: never hold the agent back, just record the outcome
        transcript = Path(data['transcript_path']) if data.get('transcript_path') else None
        turn_ended(board, run, task, data.get('last_assistant_message') or Claude.last_words(transcript))
        return None
    if task is None or task['status'] != run['column_id']:
        return None  # prioritization, or the task was moved: reported
    run_id = str(run['id'])
    counter = board.root / 'runs' / f'{run_id}.stops'
    try:
        blocks = int(counter.read_text() or 0)
    except (OSError, ValueError):
        blocks = 0
    if blocks >= MAX_STOP_BLOCKS:
        return None
    counter.parent.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(blocks + 1))
    column = board.column(run['column_id'], task['project'])
    finish = (
        f'`tandem review {task["id"]} approve|changes -m "<summary>"`'
        if run['kind'] == 'review' or (run['kind'] == 'custom' and column['on_changes'])
        else f'`tandem move {task["id"]} next -m "<summary>"`'
    )
    give_up = f'`tandem move {task["id"]} {column["on_fail"]} -m "<what blocks you>"`' if column['on_fail'] else ''
    label = board.status_label(task['status'], task['project'])
    reason = (
        f'You have not reported to Tandem: task #{task["id"]} is still in "{label}". '
        f'Finish the job as the first message says and record the outcome with {finish}'
        + (f', or, if you cannot finish, {give_up} and `tandem edit {task["id"]} --assign human`.' if give_up else '.')
    )
    return {'decision': 'block', 'reason': reason}


def codex_turn(payload: str = '') -> None:
    """Codex `notify`: called with a JSON argument after every turn of an interactive session."""
    try:
        data = json.loads(payload or '{}')
    except json.JSONDecodeError:
        return
    if not isinstance(data, dict) or data.get('type') != 'agent-turn-complete':
        return
    if found := board_run():
        turn_ended(*found, str(data.get('last-assistant-message') or ''))


EVENTS = {'session-start': session_start, 'stop': stop}


def run(event: str, payload: str = '') -> None:
    out: dict[str, Any] | None = None
    try:
        if event == 'codex-turn':
            codex_turn(payload)  # Codex reads nothing back
        else:
            out = EVENTS[event]()
    except Exception:  # noqa: BLE001 - a hook must never break the agent's session
        out = None
    if out:
        print(json.dumps(out, ensure_ascii=False))
