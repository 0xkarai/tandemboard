"""`tandem run ID --attach`: runs a board session interactively in the terminal window the board opened.

The runner writes the session's command line to `runs/<id>.launch.json` and opens a terminal window with this
command. Here the agent starts with the terminal as its screen, so the human watches it work and can step in.
The run is marked done by the stop hook (Claude) or the notify hook (Codex) once the agent has reported; if the
human closes the session earlier, the runner's usual failure handling applies when this process exits.
"""

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from tandemboard.db import Board
from tandemboard.i18n import tr
from tandemboard.proc import start_time, terminate_tree
from tandemboard.runner import STOP_GRACE, Runner, launch_file, resume_command


def attach(board: Board, run_id: int) -> int:
    run = board.get_run(run_id)
    launch = launch_file(board.root, run_id)
    if run['status'] != 'running' or run['mode'] != 'terminal' or not launch.is_file():
        print(tr('Run {id} is not waiting for a terminal window.', id=run_id))
        return 1
    spec: dict[str, Any] = json.loads(launch.read_text(encoding='utf-8'))
    env = {**os.environ, **spec['env']}
    env.pop('CLAUDECODE', None)
    here = str(Path(sys.argv[0]).resolve().parent)  # board sessions call `tandem`: make sure it is found
    env['PATH'] = os.pathsep.join([here, env.get('PATH', '')])
    target = f'#{run["task_id"]} ' if run['task_id'] else ''
    print(tr('Tandem · {target}{job} · run {id}', target=target, job=run['kind'], id=run_id) + '\n', flush=True)
    try:
        child = subprocess.Popen(spec['argv'], cwd=spec['cwd'], env=env)
    except OSError as exc:
        print(tr('Could not start the agent: {error}', error=exc))
        Runner(board).finish_terminal(run, None, tr('Could not start the agent: {error}', error=exc))
        return 1
    launch.unlink(missing_ok=True)  # it holds the prompt; the agent has it now
    if board.update_run_if(run_id, ('running',), pid=os.getpid(), pid_started=start_time(os.getpid())) is None:
        terminate_tree(child.pid)  # stopped from the board while the window was opening (Windows: a .cmd shim too)
    stopping = threading.Event()

    def stop(*_: object) -> None:  # "Stop" on the board (on Windows the runner ends the whole tree itself)
        stopping.set()
        child.terminate()

    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C belongs to the agent's screen
    signal.signal(signal.SIGTERM, stop)
    # the window was closed (SIGHUP; a console close event arrives as SIGBREAK on Windows): end the agent and clean
    # up like after "Stop"; if this process is killed anyway, the runner removes a leftover copy (sweep_copies)
    for name in ('SIGHUP', 'SIGBREAK'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    code = wait_child(child, stopping)
    runner = Runner(board)
    try:
        runner.finish_terminal(board.get_run(run_id), code)
    finally:
        run = runner.drop_copy(board.get_run(run_id))
    with contextlib.suppress(OSError):  # the window may be gone already
        print('\n' + tr('Session {state}.', state=tr({'done': 'finished'}.get(run['status'], run['status']))))
        if cmd := resume_command(run, board.settings()['agent']['commands']):
            print(tr('Continue it later: {cmd}', cmd=cmd))
    return code


def wait_child(child: subprocess.Popen[bytes], stopping: threading.Event, grace: float = STOP_GRACE / 2) -> int:
    """Wait for the agent; once it was asked to stop, kill it if it is still running `grace` seconds later
    (before the runner's own STOP_GRACE runs out and it kills this process, which would orphan the agent)."""
    deadline: float | None = None
    while True:
        try:
            return child.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            if not stopping.is_set():
                continue
            deadline = deadline or time.monotonic() + grace
            if time.monotonic() >= deadline:
                child.kill()
