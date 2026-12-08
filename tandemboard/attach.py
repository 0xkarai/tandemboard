"""`tandem run ID --attach`: runs a board session interactively in the terminal window the board opened.

The runner writes the session's command line to `runs/<id>.launch.json` and opens a terminal window with this
command. Here the agent starts with the terminal as its screen, so the human watches it work and can step in.
The run is marked done by the stop hook (Claude) or the notify hook (Codex) once the agent has reported; if the
human closes the session earlier, the runner's usual failure handling applies when this process exits.
"""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from tandemboard.db import Board
from tandemboard.i18n import tr
from tandemboard.proc import start_time
from tandemboard.runner import Runner, launch_file, resume_command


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
        child.terminate()  # stopped from the board while the window was opening
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C belongs to the agent's screen
    signal.signal(signal.SIGTERM, lambda *_: child.terminate())  # "Stop" on the board (Windows ends the tree)
    code = child.wait()
    Runner(board).finish_terminal(board.get_run(run_id), code)
    run = board.get_run(run_id)
    print('\n' + tr('Session {state}.', state=tr({'done': 'finished'}.get(run['status'], run['status']))))
    if cmd := resume_command(run):
        print(tr('Continue it later: {cmd}', cmd=cmd))
    return code
