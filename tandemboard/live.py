"""Following a board session live: a readable view of its log, and a terminal window to watch it in.

Board sessions are headless (`claude -p --output-format stream-json`, `codex exec --json`): every step lands in the
run's log as one JSON line. `pretty()` turns those lines into what a human wants to see (what the agent says, which
commands it runs, what failed), `follow()` prints them as they come, and `open_terminal()` starts a terminal window
running `tandem run ID --follow`. When the session is over, `follow()` offers to continue it interactively.
"""

import contextlib
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO

from tandemboard import agents
from tandemboard.db import Board
from tandemboard.i18n import tr
from tandemboard.workflow import is_terminal_path

ACTIVE = ('queued', 'running')
STATE = {'done': 'finished', 'failed': 'failed', 'cancelled': 'stopped', 'running': 'running', 'queued': 'queued'}
SHORT = 160


def short(text: Any, limit: int = SHORT) -> str:
    one = ' '.join(str(text or '').split())
    return one if len(one) <= limit else one[: limit - 1] + '…'


def tool_call(name: str, args: dict[str, Any]) -> str:
    if name == 'Bash':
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
    return codex_event(event) if cli == 'codex' else claude_event(event)


def pretty(cli: str, text: str) -> str:
    return '\n'.join(out for line in text.splitlines() for out in pretty_line(cli, line))


def log_of(run: dict[str, Any]) -> Path | None:
    """Where a session writes its steps: the run log, or for a session in a terminal window its transcript."""
    if run.get('log_path'):
        return Path(run['log_path'])
    if run.get('mode') == 'terminal' and run.get('cli') == 'claude':
        return agents.Claude.transcript(run.get('session_id') or '')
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


def tandem_command(run_id: int, home: Path, flag: str) -> str:
    tandem = Path(sys.argv[0]).resolve()
    exe = str(tandem) if tandem.name.startswith('tandem') and tandem.exists() else 'tandem'
    if os.name == 'nt':  # cmd.exe: no VAR=value prefix, double quotes only
        return f'set "TANDEM_HOME={home}" && "{exe}" run {run_id} {flag}'
    return f'TANDEM_HOME={shlex.quote(str(home))} {shlex.quote(exe)} run {run_id} {flag}'


def follow_command(run_id: int, home: Path) -> str:
    return tandem_command(run_id, home, '--follow')


def attach_command(run_id: int, home: Path) -> str:
    return tandem_command(run_id, home, '--attach')


def applescript(text: str) -> str:
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def warp_launch(command: str) -> str:
    """Warp runs commands only from a launch configuration: write one per command and open it by its name.

    Warp finds a configuration from a `warp://launch/<name>` link by the `name` inside the file; it does not accept
    an absolute path there ("couldn't turn launch link into path").
    """
    folder = Path.home() / '.warp' / 'launch_configurations'
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob('tandem-*.yaml'):  # launched long ago
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
    name = f'tandem-{hashlib.sha1(command.encode()).hexdigest()[:10]}'
    (folder / f'{name}.yaml').write_text(
        f'---\nname: {name}\nwindows:\n  - tabs:\n      - title: Tandem\n        layout:\n'
        f'          cwd: {json.dumps(str(Path.home()))}\n          commands:\n            - exec: {json.dumps(command)}\n',
        encoding='utf-8',
    )
    return f'warp://launch/{urllib.parse.quote(name)}'


def detected_terminal() -> str:
    """The terminal `tandem serve` was started from: on macOS that is the one the human uses."""
    program = os.environ.get('TERM_PROGRAM', '')
    if sys.platform == 'darwin':
        return {'WarpTerminal': 'warp', 'iTerm.app': 'iterm', 'ghostty': 'ghostty'}.get(program, 'terminal')
    if program == 'ghostty' and os.name != 'nt' and shutil.which('ghostty'):
        return 'ghostty'
    return 'system'


def ghostty_script(command: str) -> str:
    """AppleScript for a new Ghostty window (Ghostty 1.3+) that types `command` into the human's shell.

    Like Terminal and iTerm the command goes into a shell, so the window stays open after it ends.
    """
    return (
        'tell application "Ghostty"\nactivate\n'
        'set cfg to new surface configuration\n'
        f'set initial input of cfg to {applescript(command)} & linefeed\n'
        'new window with configuration cfg\nend tell'
    )


# macOS apps the board drives by name (AppleScript or a launch link), wherever they are installed
MAC_APPS = {'terminal': 'terminal', 'iterm': 'iterm', 'iterm2': 'iterm', 'warp': 'warp', 'ghostty': 'ghostty'}
# how a terminal program takes the command to run in its window; the others take `-e`
EXEC_ARGS = {'gnome-terminal': ['--'], 'kitty': [], 'wezterm': ['start', '--'], 'wezterm-gui': ['start', '--']}


def app_bundle(path: Path) -> Path | None:
    """The `.app` a path is or lies in (`/Applications/kitty.app/Contents/MacOS/kitty` → `kitty.app`)."""
    return next((p for p in (path, *path.parents) if p.suffix.lower() == '.app'), None)


def bundle_executable(app: Path) -> Path | None:
    """The program inside a macOS app, from its Info.plist."""
    with contextlib.suppress(OSError, ValueError, plistlib.InvalidFileException):
        with (app / 'Contents' / 'Info.plist').open('rb') as f:
            name = plistlib.load(f).get('CFBundleExecutable')
        if name and (app / 'Contents' / 'MacOS' / name).is_file():
            return app / 'Contents' / 'MacOS' / name
    return None


def path_terminal_argv(command: str, path: Path) -> list[str] | str | None:
    """How to open a terminal given by its path. A known macOS app gives its name (handled like the setting)."""
    app = app_bundle(path)
    if sys.platform == 'darwin' and app is None:
        # a link into an app (Homebrew's `/opt/homebrew/bin/ghostty` → `Ghostty.app/Contents/MacOS/ghostty`)
        with contextlib.suppress(OSError, RuntimeError):
            app = app_bundle(path.resolve())
    if sys.platform == 'darwin' and app is not None:
        known = MAC_APPS.get(app.stem.lower().replace(' ', ''))
        if known:
            return known
        program = path if path.is_file() and path != app else bundle_executable(app)
    else:
        program = path if path.is_file() else None
    if program is None:
        print(tr('Terminal not found: {path}', path=str(path)), file=sys.stderr)
        return None
    name = program.stem.lower() if os.name == 'nt' else program.name.lower()  # `alacritty.exe` → `alacritty`
    if os.name == 'nt':
        # Windows Terminal takes the command as it is; the others need their flag like on Linux
        return [str(program), *([] if name == 'wt' else EXEC_ARGS.get(name, ['-e'])), 'cmd', '/k', command]
    return [str(program), *EXEC_ARGS.get(name, ['-e']), 'sh', '-c', f'{command}; exec $SHELL']


def terminal_argv(command: str, terminal: str = 'auto') -> list[str] | None:
    """How to open a terminal window running `command`.

    `terminal` is the board setting: auto | terminal | iterm | warp | ghostty | a path to a terminal app or program |
    a command with {cmd}. With auto, the `TANDEM_TERMINAL` variable may name one, else the terminal the board was
    started from is used.
    """
    choice = terminal if terminal and terminal != 'auto' else os.environ.get('TANDEM_TERMINAL', '') or 'auto'
    if '{cmd}' in choice:
        if os.name == 'nt':
            return ['cmd', '/c', choice.replace('{cmd}', command)]
        return ['/bin/sh', '-c', choice.replace('{cmd}', shlex.quote(command))]
    if is_terminal_path(choice):
        found = path_terminal_argv(command, Path(choice).expanduser())
        if not isinstance(found, str):
            return found
        choice = found
    if sys.platform == 'darwin':
        app = choice.lower() if choice != 'auto' else detected_terminal()
        if app == 'warp':
            return ['open', warp_launch(command)]
        if app == 'ghostty':
            return ['osascript', '-e', ghostty_script(command)]
        if app == 'iterm':
            # typed into the human's own shell, like Terminal's `do script`: the window stays open afterwards.
            # Always our own new window: after a launch `current window` may be a restored session that is still
            # running a program. A just-launched iTerm first opens its startup/restored windows; wait for them so
            # ours opens on top. That may leave an empty startup window, which is safer than typing into an old one.
            script = (
                'set fresh to not (application "iTerm" is running)\n'
                'tell application "iTerm"\nactivate\n'
                'if fresh then\nrepeat 50 times\nif (count of windows) > 0 then exit repeat\ndelay 0.1\nend repeat\n'
                'end if\n'
                'set w to (create window with default profile)\n'
                f'tell current session of w to write text {applescript(command)}\nend tell'
            )
        else:
            script = f'tell application "Terminal"\nactivate\ndo script {applescript(command)}\nend tell'
        return ['osascript', '-e', script]
    if os.name == 'nt':
        return ['cmd', '/c', 'start', 'cmd', '/k', command]
    shell = f'{command}; exec $SHELL'
    app = choice.lower() if choice != 'auto' else detected_terminal()
    if app == 'ghostty':
        if shutil.which('ghostty'):
            return ['ghostty', '-e', 'sh', '-c', shell]
        print(tr('Ghostty is not installed; using another terminal.'), file=sys.stderr)
    for term, flag in (
        ('x-terminal-emulator', '-e'),
        ('gnome-terminal', '--'),
        ('konsole', '-e'),
        ('kitty', ''),
        ('alacritty', '-e'),
        ('ghostty', '-e'),
        ('xterm', '-e'),
    ):
        if shutil.which(term):
            return [term, *([flag] if flag else []), 'sh', '-c', shell]
    return None


def open_terminal(command: str, terminal: str = 'auto') -> bool:
    argv = terminal_argv(command, terminal)
    if not argv:
        return False
    quick = argv[0] in ('open', 'osascript')  # they hand the work to the app and exit: their status is the answer
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE if quick else subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return False
    if not quick:
        return True
    try:
        _, err = proc.communicate(timeout=10)  # longer would stall the runner loop and the Terminal button
    except subprocess.TimeoutExpired:  # e.g. macOS still asks whether the board may control the terminal app
        return True
    if proc.returncode:
        print(tr('Could not open a terminal window: {error}', error=(err or '').strip()), file=sys.stderr)
        return False
    return True
