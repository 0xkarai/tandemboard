"""Following a board session live: a readable view of its log, and a terminal window to watch it in.

Board sessions are headless (`claude -p --output-format stream-json`, `codex exec --json`,
`kimi -p --output-format stream-json`): every step lands in the
run's log as one JSON line. `pretty()` turns those lines into what a human wants to see (what the agent says, which
commands it runs, what failed), `follow()` prints them as they come; `terminal.open_window()` starts a terminal
window running `tandem run ID --follow`. When the session is over, `follow()` offers to continue it interactively.
"""

import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO

from tandemboard import agents
from tandemboard.db import Board
from tandemboard.i18n import tr
from tandemboard.models import Run

ACTIVE = ('queued', 'running')
STATE = {
    'done': 'finished',
    'failed': 'failed',
    'cancelled': 'stopped',
    'interrupted': 'interrupted',
    'running': 'running',
    'queued': 'queued',
}
SHORT = 160


def short(text: Any, limit: int = SHORT) -> str:
    one = ' '.join(str(text or '').split())
    return one if len(one) <= limit else one[: limit - 1] + '…'


def tool_call(name: str, args: dict[str, Any]) -> str:
    if name == 'Bash' or isinstance(args.get('command'), str):  # Kimi calls its shell tool differently
        return f'$ {short(args.get("command"), 300)}'
    for key in ('file_path', 'path', 'pattern', 'url', 'query', 'skill', 'description'):
        if args.get(key):
            return f'▸ {name} {short(args[key])}'
    return f'▸ {name}'


def tool_output(content: Any) -> str:
    if isinstance(content, list):
        content = ' '.join(str(c.get('text', '')) for c in content if isinstance(c, dict))
    return short(content)


def claude_event(event: dict[str, Any]) -> list[str]:
    kind = event.get('type')
    if kind == 'system' and event.get('subtype') == 'init':
        return [' · '.join(x for x in (tr('session started'), event.get('model', ''), event.get('cwd', '')) if x)]
    if kind == 'assistant':
        out = []
        for part in (event.get('message') or {}).get('content') or []:
            if part.get('type') == 'text' and part.get('text', '').strip():
                out.append(part['text'].strip())
            elif part.get('type') == 'tool_use':
                out.append(tool_call(part.get('name', ''), part.get('input') or {}))
        return out
    if kind == 'user':
        return [
            f'  ✗ {tool_output(part.get("content"))}'
            for part in (event.get('message') or {}).get('content') or []
            if isinstance(part, dict) and part.get('type') == 'tool_result' and part.get('is_error')
        ]
    if kind == 'result':
        cost = event.get('total_cost_usd')
        state = tr('failed') if event.get('is_error') else tr('finished')
        money = '' if not isinstance(cost, int | float) else f' · ${cost:.2f}' if cost >= 0.01 else ' · <$0.01'
        return [f'── {state}{money} ──']
    return []


def codex_event(event: dict[str, Any]) -> list[str]:
    kind = event.get('type')
    item = event.get('item') or {}
    if kind == 'thread.started':
        return [f'{tr("session started")} · {event.get("thread_id", "")}']
    if kind in ('turn.failed', 'error'):
        return [f'✗ {short((event.get("error") or {}).get("message") or event.get("message"), 600)}']
    if kind == 'turn.completed':
        return [f'── {tr("finished")} ──']
    if kind == 'item.started' and item.get('type') == 'command_execution':
        return [f'$ {short(item.get("command"), 300)}']
    if kind != 'item.completed':
        return []
    match item.get('type'):
        case 'agent_message':
            return [str(item.get('text', '')).strip()]
        case 'command_execution' if item.get('exit_code') not in (0, None):
            return [f'  ✗ exit {item.get("exit_code")}: {short(item.get("aggregated_output"))}']
        case 'file_change':
            return [f'▸ {c.get("kind", "edit")} {c.get("path", "")}' for c in item.get('changes') or []]
        case 'web_search':
            return [f'▸ search {short(item.get("query"))}']
        case 'mcp_tool_call':
            return [f'▸ {item.get("server", "")}.{item.get("tool", "")}']
    return []


def kimi_event(event: dict[str, Any]) -> list[str]:
    """`kimi -p --output-format stream-json`: chat messages (assistant text and tool calls) and meta events."""
    if event.get('type') == 'error':
        return [f'✗ {short(event.get("message"), 600)}']
    if event.get('type') == 'session.resume_hint':
        return [f'── {tr("finished")} ──']
    if event.get('role') != 'assistant':
        return []
    out = [str(event['content']).strip()] if str(event.get('content') or '').strip() else []
    for call in event.get('tool_calls') or []:
        fn = (call.get('function') if isinstance(call, dict) else None) or {}
        try:
            args = json.loads(fn.get('arguments') or '{}')
        except json.JSONDecodeError:
            args = {}
        out.append(tool_call(str(fn.get('name', '')), args if isinstance(args, dict) else {}))
    return out


EVENTS: dict[str, Callable[[dict[str, Any]], list[str]]] = {'codex': codex_event, 'kimi': kimi_event}


def pretty_line(cli: str, line: str) -> list[str]:
    line = line.rstrip('\n')
    if not line.strip():
        return []
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return [line]  # stderr of the agent, a crash: show as is
    if not isinstance(event, dict):
        return [line]
    return EVENTS.get(cli, claude_event)(event)


def pretty(cli: str, text: str) -> str:
    return '\n'.join(out for line in text.splitlines() for out in pretty_line(cli, line))


def log_of(run: Run) -> Path | None:
    """Where a session writes its steps: the run log, or for a session in a terminal window its transcript."""
    if run.get('log_path'):
        return Path(run['log_path'])
    if run.get('mode') == 'terminal' and run.get('cli'):
        return agents.adapter(run['cli']).transcript(run.get('session_id') or '')
    return None


def lines_of(where: Callable[[], Path | None], alive: Callable[[], bool], poll: float) -> Iterator[str]:
    """Lines of a growing log until its session ends; waits for the file while the run is queued."""
    while (path := where()) is None or not path.is_file():
        if not alive():
            return
        time.sleep(poll)
    with path.open(encoding='utf-8', errors='replace') as fh:
        buf = ''
        while True:
            chunk = fh.readline()
            if chunk:
                buf += chunk
                if buf.endswith('\n'):
                    yield buf
                    buf = ''
                continue
            if not alive():
                if buf:
                    yield buf
                return
            time.sleep(poll)


def follow(board: Board, run_id: int, out: TextIO = sys.stdout, poll: float = 0.5, interactive: bool = True) -> None:
    run = board.get_run(run_id)
    target = f'#{run["task_id"]} ' if run['task_id'] else ''
    print(tr('Tandem · {target}{job} · run {id}', target=target, job=run['kind'], id=run_id), file=out)
    if run['status'] == 'queued':
        print(tr('waiting for a free slot…'), file=out)
    out.flush()

    def alive() -> bool:
        return board.get_run(run_id)['status'] in ACTIVE

    shown: set[str] = set()
    for line in lines_of(lambda: log_of(board.get_run(run_id)), alive, poll):
        cli = board.get_run(run_id)['cli']
        for text in pretty_line(cli, line):
            print(text, file=out)
            shown.add(text.strip())
        out.flush()
    run = board.get_run(run_id)
    print(tr('Session {state}.', state=tr(STATE.get(run['status'], run['status']))), file=out)
    if run['result'] and run['result'].strip() not in shown:
        print('\n' + run['result'], file=out)
    out.flush()
    if not run['session_id'] or not interactive or not sys.stdin.isatty():
        return
    adapter = agents.adapter(run['cli'])
    try:
        input('\n' + tr('Press Enter to continue this session in {cli}, Ctrl+C to quit.', cli=run['cli']))
    except (EOFError, KeyboardInterrupt):
        print()
        return
    cwd = run['cwd'] if run['cwd'] and Path(run['cwd']).is_dir() else os.getcwd()
    os.chdir(cwd)
    argv = adapter.resume_argv(run['session_id'], board.settings()['agent']['commands'].get(run['cli'], ''))
    os.execvp(argv[0], argv)  # the human asked to continue the session in this terminal
