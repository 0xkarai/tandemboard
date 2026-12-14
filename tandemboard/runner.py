"""Starts agent sessions (Claude Code or Codex, headless) for column jobs and board actions, and tracks them.

The runner lives inside `tandem serve`. It watches status changes in the database (so moves made from the CLI
count too), queues a run when a task enters a column with a job, starts queued runs within the limits, and
records the outcome. Every session keeps its id, so the human can reopen it (`claude --resume`, `codex resume`).
"""

import contextlib
import json
import logging
import logging.handlers
import os
import shlex
import sqlite3
import subprocess
import sys
import threading
import uuid
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from tandemboard import agents, permissions
from tandemboard.agents import Job
from tandemboard.context import task_brief
from tandemboard.db import Board, NotFoundError, now
from tandemboard.i18n import tr
from tandemboard.models import Column, PauseState, Run, Settings, Task
from tandemboard.proc import alive, start_time, terminate_tree, wait_gone
from tandemboard.prompts import SYSTEM, find_rules, prioritize_prompt, rules_block, task_prompt
from tandemboard.terminal import attach_command, open_window
from tandemboard.workflow import col

SYSTEM_AUTHOR = 'tandem'
STOP_HOOK = 'tandem hook stop'
LOG_FILE = 'runner.log'
MAX_REAP_ERRORS = 5  # ticks in a row a run may fail to be checked or finished before the runner fails it
STOP_GRACE = 5.0  # seconds an agent gets to exit after Stop before it is killed

log = logging.getLogger('tandemboard.runner')


def session_env(base: Mapping[str, str], extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment of an agent session: a fresh top-level agent (not a child of ours) that finds `tandem`."""
    env = {**base, **(extra or {})}
    env.pop('CLAUDECODE', None)
    env['PATH'] = os.pathsep.join([str(Path(sys.argv[0]).resolve().parent), env.get('PATH', '')])
    return env


def setup_logging(root: Path) -> Path:
    """Runner errors go to `<board>/runner.log` and to the console of `tandem serve`."""
    path = root / LOG_FILE
    for handler in log.handlers:
        if getattr(handler, 'tandem_root', None) == root:
            return path
    for handler in list(log.handlers):  # the board moved (tests, another TANDEM_HOME): drop the old handlers
        if hasattr(handler, 'tandem_root'):
            log.removeHandler(handler)
            handler.close()
    root.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s')
    to_file = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding='utf-8')
    to_console = logging.StreamHandler()
    for handler in (to_file, to_console):
        handler.setFormatter(fmt)
        handler.tandem_root = root  # type: ignore[union-attr]  # marks the handlers this board added
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    return path


def agent_available(cli: str | None = None, commands: dict[str, str] | None = None) -> bool:
    commands = commands or {}
    return agents.available(cli, commands.get(cli, '')) if cli else bool(agents.installed(commands))


def resume_command(run: Run, commands: dict[str, str] | None = None) -> str:
    """The command that reopens a run's session; `commands` is the board's `agent.commands` setting."""
    cli = run.get('cli') or 'claude'
    custom = (commands or {}).get(cli, '')
    return agents.adapter(cli).resume(run.get('cwd') or '', run.get('session_id') or '', custom)


def stop_hook_settings() -> dict[str, Any]:
    """Claude Code settings for one run: before the session stops, `tandem hook stop` checks it reported."""
    return {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': STOP_HOOK, 'timeout': 30}]}]}}


TERMINAL_GRACE = 120  # seconds for a terminal window to open and start `tandem run ID --attach`


def launch_file(root: Path, run_id: int) -> Path:
    return root / 'runs' / f'{run_id}.launch.json'


def age(iso: str | None) -> float:
    if not iso:
        return 0.0
    try:
        return (datetime.fromisoformat(now()) - datetime.fromisoformat(iso)).total_seconds()
    except ValueError:
        return 0.0


def run_name(run: Run) -> str:
    return (
        f'tandem-{run["task_id"]}-{run["kind"]}-{run["id"]}' if run['task_id'] else f'tandem-{run["kind"]}-{run["id"]}'
    )


COPY_SUFFIX = '-copy'  # worktree names of Codex sessions that must not change the code: removed when they end


def claude_worktree(run: Run) -> Path | None:
    """The worktree `claude --worktree NAME` made for a session, if it is still there."""
    if run.get('cli') != 'claude' or not run.get('cwd'):
        return None
    path = Path(run['cwd']) / '.claude' / 'worktrees' / run_name(run)
    return path if path.is_dir() else None


def git(cwd: Path, *args: str) -> str:
    """Output of a git command in cwd, '' when it fails (not a repository, git missing)."""
    try:
        out = subprocess.run(
            ['git', *args], cwd=cwd, capture_output=True, text=True, timeout=20, check=False, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    return out.stdout.strip() if out.returncode == 0 else ''


def leftovers(cwd: Path) -> dict[str, Any]:
    """What a stopped session left in its working copy: branch, changed files not committed, commits not pushed
    to any remote. Empty when cwd is not a git working copy."""
    if not cwd.is_dir() or not git(cwd, 'rev-parse', '--is-inside-work-tree'):
        return {}
    changed = [line for line in git(cwd, 'status', '--porcelain').splitlines() if line.strip()]
    unpushed = git(cwd, 'rev-list', '--count', 'HEAD', '--not', '--remotes')
    return {
        'branch': git(cwd, 'rev-parse', '--abbrev-ref', 'HEAD'),
        'changed': len(changed),
        'unpushed': int(unpushed) if unpushed.isdigit() else 0,
    }


def interrupt_report(run: Run, board: Board, commands: dict[str, str] | None = None) -> str:
    """For the human and the next session: what Stop all interrupted, what it left behind, how to continue."""
    lines = [tr('Stopped by the human (Stop all).')]
    # only a session's own worktree: a read-only job works in the human's checkout, its changes are not the agent's
    own = bool(run['task_id'] and run['cwd']) and Path(run['cwd']).name == run_name(run)
    left = leftovers(Path(run['cwd'])) if own else {}
    if left:
        where = tr('Working copy: `{path}`, branch `{branch}`.', path=run['cwd'], branch=left['branch'] or '?')
        lines.append(where)
        if left['changed'] or left['unpushed']:
            lines.append(
                tr(
                    'Not sent yet: {changed} changed file(s) not committed, {unpushed} commit(s) not pushed.',
                    changed=left['changed'],
                    unpushed=left['unpushed'],
                )
            )
        else:
            lines.append(tr('Nothing left unsent: everything is committed and pushed.'))
    mr = ''
    if run['task_id']:
        with contextlib.suppress(NotFoundError):
            mr = board.get_task(run['task_id'])['mr_url']
    if mr:
        lines.append(
            tr('The merge request is already open: {url}. Continue on its branch, do not open another.', url=mr)
        )
    cmd = resume_command(run, commands)
    if cmd:
        lines.append(tr('Continue this session: `{cmd}`', cmd=cmd))
    lines.append(
        tr('The board does not restart it on its own: Resume lets the queue go on, "Run now" starts a new session.')
    )
    return '\n'.join(lines)


class Runner:
    def __init__(self, board: Board, interval: float = 3.0) -> None:
        self.board = board
        self.interval = interval
        self.procs: dict[int, subprocess.Popen[bytes]] = {}
        self.deferred: dict[int, dict[str, Any]] = {}  # status events of tasks whose previous session still runs
        self.errors: dict[int, int] = {}  # consecutive reap errors per running run, see MAX_REAP_ERRORS
        self.swept: set[int] = set()  # finished runs whose leftover copy sweep_copies() tried to remove
        self._stop = threading.Event()
        # tick, cancel and queue_* take it, so the board and the background loop never act on a run at once;
        # update_run_if guards the same against other processes (hooks, `tandem run --cancel`)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._recovered = False  # recover() ran in this process

    # ---------- lifecycle ----------

    def start(self) -> None:
        if self._thread is None:
            setup_logging(self.board.root)
            self._thread = threading.Thread(target=self._loop, name='tandem-runner', daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # a bad tick must not kill the runner
                log.exception('runner tick failed')
            self._stop.wait(self.interval)

    def tick(self) -> None:
        with self._lock:
            settings = self.board.settings()
            if not self._recovered:
                self.recover()
                self._recovered = True
            self.reap()
            self.sweep_copies()
            self.scan(settings)
            self.launch(settings)

    # ---------- triggers ----------

    def scan(self, settings: Settings) -> None:
        cursor = self.board.runner_cursor()
        last = self.board.last_event_id()
        if cursor is None or not settings['features']['agent_jobs']:
            self.board.set_runner_cursor(last)  # never react to history or to moves made while jobs were off
            return
        for event in list(self.deferred.values()):  # the session that moved the task has ended by now?
            if not self.busy(event['task_id']):
                self.deferred.pop(event['task_id'], None)
                self.react(event, settings)
        for event in self.board.events_after(cursor, 'status', 'edit'):
            self.board.set_runner_cursor(event['id'])
            if event['kind'] == 'edit' and event['data'].get('assignee') != 'agent':
                continue
            if self.busy(event['task_id']):
                if event['kind'] == 'edit':
                    continue  # a session is already on it
                # an agent moves its task a moment before its process exits; start the next job after it ends
                self.deferred[event['task_id']] = event
                continue
            self.react(event, settings)

    def react(self, event: dict[str, Any], settings: Settings) -> None:
        """Handle one status event; an error is logged and skipped so the events after it still count."""
        try:
            self.on_status_event(event, settings)
        except Exception:
            log.exception('event %s of task #%s could not be handled', event['id'], event['task_id'])

    def busy(self, task_id: int) -> bool:
        return any(r['status'] in ('queued', 'running') for r in self.board.list_runs(task_id=task_id, limit=5))

    def on_status_event(self, event: dict[str, Any], settings: Settings) -> None:
        handover = event['kind'] == 'edit'  # the human assigned a task that already sits in a work column
        if handover and (event['actor'] != 'human' or event['data'].get('assignee') != 'agent'):
            return
        try:
            task = self.board.get_task(event['task_id'])
            column = self.board.column(task['status'] if handover else event['data'].get('to', ''), task['project'])
        except (NotFoundError, ValueError):
            return
        if task['status'] != column['id'] or not column['job'] or (handover and column['job'] != 'work'):
            return
        job = column['job']
        if job == 'work' and settings['agent']['work_only_agent_tasks'] and task['assignee'] == 'human':
            return  # the human took this one: they work on it themselves
        if job == 'work' and not task['assignee']:  # nobody's task dragged into the work column: the agent takes it
            task = self.board.update_task(task['id'], 'agent', SYSTEM_AUTHOR, assignee='agent')
        if job == 'review' and not task['mr_url']:
            self.note(task['id'], tr('AI review skipped: the task has no merge request link.'))
            return
        rounds = self.rounds(task['id']) if job == 'rework' else 0
        if rounds > settings['agent']['max_rounds']:
            self.give_up(task, column, tr('The AI reviewer still asks for changes after {n} rounds.', n=rounds))
            return
        self.queue_job(task, column, trigger_event_id=event['id'])

    def rounds(self, task_id: int) -> int:
        """How many 'changes requested' verdicts the task got since a human last moved it."""
        events = self.board.detail(task_id)['events']
        count = 0
        for e in reversed(events):
            if e['kind'] != 'status':
                continue
            if e['actor'] == 'human':
                break
            if e['data'].get('verdict') == 'changes':
                count += 1
        return count

    def queue_job(self, task: Task, column: Column, trigger_event_id: int | None = None) -> Run:
        with self._lock:
            active = [r for r in self.board.list_runs(task_id=task['id']) if r['status'] in ('queued', 'running')]
            if active:
                raise ValueError(tr('task #{id} already has an agent session running', id=task['id']))
            return self.board.create_run(
                column['job'],
                task_id=task['id'],
                project=task['project'],
                component=task['component'],
                column_id=column['id'],
                trigger_event_id=trigger_event_id,
            )

    def start_job(self, task_id: int) -> Run:
        """Queues the job of the column the task is in now (`tandem job` and the board's button)."""
        task = self.board.get_task(task_id)
        column = self.board.column(task['status'], task['project'])
        if not column['job']:
            raise ValueError(tr('column {id} has no agent job', id=column['id']))
        return self.queue_job(task, column)

    def queue_prioritize(self, project: str, column_id: str | None = None, extra: str = '') -> Run:
        """Queues ordering a column by an agent; without a column, the project's first queue column."""
        column = self.board.column(column_id or self.board.first_queue(project), project)
        with self._lock:
            busy = [
                r
                for r in self.board.list_runs(limit=200)
                if r['kind'] == 'prioritize' and r['status'] in ('queued', 'running') and r['project'] == project
            ]
            if busy:
                raise ValueError(tr('prioritization is already running for this project'))
            return self.board.create_run('prioritize', project=project, column_id=column['id'], extra=extra.strip())

    # ---------- launching ----------

    def launch(self, settings: Settings) -> None:
        running = len([r for r in self.board.list_runs(status='running', limit=100)])
        for run in reversed(self.board.list_runs(status='queued', limit=100)):
            if running >= settings['agent']['max_parallel']:
                return
            if self.board.queue_paused(run['project']):
                continue  # Stop all paused this queue: the run waits for Resume
            try:
                self.start_run(run, settings)
            except Exception as exc:  # noqa: BLE001 -- logged in crashed(); one broken run must not block the queue
                # the agent may already be up (the error came after Popen or the terminal opened): stop it first,
                # a failed run must not leave an agent working that nobody tracks
                self.stop_process(run, self.procs.pop(run['id'], None))
                self.crashed(run, exc, 'could not start')
                continue
            running += 1

    def workdir(self, project: str, component: str) -> Path | None:
        links = [d for d in self.board.project_dirs() if d['project'] == project and Path(d['path']).is_dir()]
        for want in (component, ''):
            for link in links:
                if link['component'] == want:
                    return Path(link['path'])
        return Path(links[0]['path']) if links else None

    def start_run(self, run: Run, settings: Settings) -> None:
        agent = settings['agent']
        project = self.board.project_settings(run['project'])
        cwd = self.workdir(run['project'], run['component'])
        task = self.board.get_task(run['task_id']) if run['task_id'] else None
        cli = (task['cli'] if task else '') or project['cli'] or agent['cli']  # the task's own choice comes first
        custom = agent['commands'].get(cli, '')
        if not agents.available(cli, custom):
            name = agents.command(cli, custom)[0]
            self.finish(run, 'failed', tr('{cli} is not installed or not on PATH.', cli=name))
            return
        column = self.board.column(run['column_id'], run['project'])
        read_only = permissions.is_read_only(run['kind'], column['access'])
        waiting = permissions.blocking(permissions.gaps(cli, run['kind'], column['access']), agent['accepted_gaps'])
        if waiting:  # a limit the agent CLI cannot enforce: the human decides before anything starts
            why = ' '.join(tr(permissions.GAPS[g]) for g in waiting)
            self.finish(run, 'failed', tr('Not started: {why} Decide in Settings → Agents.', why=why))
            return
        if run['kind'] == 'prioritize':
            rules, _ = find_rules('prioritize', project['rules']['prioritize'], cwd)
            prompt = prioritize_prompt(
                run['project'], column, self.board.status_label(column['id'], run['project']), run['extra'], rules
            )
            cwd = cwd or self.board.root
            write = False
        else:
            if task is None or cwd is None:
                hint = f'tandem project link {shlex.quote(run["project"] or "NAME")} <dir>'
                self.finish(run, 'failed', tr('No directory is linked to this project. Link one: {hint}', hint=hint))
                return
            configured = column['instructions'] if run['kind'] == 'custom' else project['rules'][run['kind']]
            rules = rules_block(run['kind'], configured, cwd)
            brief = task_brief(self.board, task['id'])
            prompt = task_prompt(run['kind'], task, column, rules, column['on_fail'], brief)
            write = run['kind'] in ('work', 'rework') or (run['kind'] == 'custom' and column['access'] == 'write')
        # a model setting belongs to the agent it was set for: a task that picked another agent skips it (default model)
        board_models = cli == agent['cli']
        project_model = project['model'] if cli == (project['cli'] or agent['cli']) else ''
        model = (agent['models'].get(run['kind']) if board_models else '') or project_model
        model = model or (agent['model'] if board_models else '')
        name = run_name(run)
        adapter = agents.adapter(cli)
        job = Job(
            kind=run['kind'],
            prompt=prompt,
            system=SYSTEM,
            cwd=cwd,
            session_id=str(uuid.uuid4()) if cli == 'claude' else f'run-{run["id"]}',
            name=(f'tandem #{run["task_id"]} {run["kind"]}' if run['task_id'] else f'tandem {run["kind"]}'),
            write=write,
            model=model,
            budget_usd=agent['max_budget_usd'],
            extra_tools=project['allowed_tools'],
            home=self.board.root,
            settings={'_permission_mode': agent['permission_mode']},
            command=agents.command(cli, custom),
        )
        if cli == 'claude':
            job.settings.update(stop_hook_settings())
            if run['task_id'] and write:
                job.worktree = name
        elif (run['task_id'] and write) or (read_only and cwd != self.board.root):
            # Codex cannot be kept out of the folder it works in: sessions that must not change the code get a
            # throwaway copy, whose commits would fail (the repository's .git is not writable for them)
            copy = name + COPY_SUFFIX if read_only else name
            try:
                job.cwd = agents.make_worktree(cwd, self.board.root, copy, branch=run['kind'] == 'work')
                agents.copy_rules(cwd, job.cwd)
            except (OSError, subprocess.SubprocessError) as exc:
                if run['kind'] != 'prioritize':
                    self.finish(run, 'failed', tr('Could not create a git worktree: {error}', error=exc))
                    return
                job.cwd = self.board.root  # not a git repository: order the tasks without the code at hand
        logs = self.board.root / 'runs'
        logs.mkdir(parents=True, exist_ok=True)
        env = session_env(
            os.environ,
            {
                'TANDEM_HOME': str(self.board.root),
                'TANDEM_AUTHOR': f'{cli}-{run["kind"]}',
                'TANDEM_RUN_ID': str(run['id']),
                'TANDEM_PROJECT': run['project'],
                'TANDEM_COMPONENT': run['component'],
            },
        )
        for key in permissions.REVIEW_TOKENS:
            env.pop(key, None)
        tokens = permissions.review_env() if read_only else {}
        env.update(tokens)  # gh and glab use the reviewer token instead of the human's login
        sessions = project['sessions'] or agent['sessions']
        if sessions == 'terminal' and task is not None:
            argv = adapter.argv(job, interactive=True)
            if self.start_in_terminal(run, job, cli, argv, env, agent['terminal'], list(tokens)):
                return
            self.note(task['id'], tr('No terminal window could be opened: the session runs in the background.'))
        argv = adapter.argv(job)
        if cli == 'claude' and agent['max_turns']:
            argv += ['--max-turns', str(agent['max_turns'])]
        log_path = logs / f'{run["id"]}.log'
        try:
            with log_path.open('wb') as log:
                proc = subprocess.Popen(  # argv is built here; the prompt is a single argument, no shell
                    argv,
                    cwd=job.cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    start_new_session=os.name != 'nt',
                )
        except OSError as exc:
            self.finish(run, 'failed', tr('Could not start the agent: {error}', error=exc))
            return
        self.procs[run['id']] = proc  # before anything can fail: launch() must find the process to stop it
        started = self.board.update_run_if(
            run['id'],
            ('queued',),
            status='running',
            cli=cli,
            pid=proc.pid,
            pid_started=start_time(proc.pid),
            session_id=job.session_id if cli == 'claude' else '',
            cwd=str(job.cwd),
            model=model,
            prompt=prompt,
            log_path=str(log_path),
            started_at=now(),
        )
        if started is None:  # cancelled from another process while it was starting
            self.stop_process({**run, 'pid': proc.pid, 'pid_started': ''}, self.procs.pop(run['id'], proc))
            return
        run = started
        if task:
            self.event(task['id'], run, 'running')
        self.stop_if_paused(run)

    def stop_if_paused(self, run: Run) -> None:
        """A run just marked running: `tandem stop` in another process may have paused its queue while it was
        starting (after launch() checked). Stop all writes the pause before it lists the running runs, so either
        it saw this run running, or this check sees the pause."""
        if self.board.queue_paused(run['project']):
            log.warning('run %s started while its queue was paused: stopping it', run['id'])
            self.interrupt(run)

    def start_in_terminal(
        self,
        run: Run,
        job: Job,
        cli: str,
        argv: list[str],
        env: dict[str, str],
        terminal: str,
        secrets: list[str] | None = None,
    ) -> bool:
        """Open a terminal window with the interactive session. `tandem run ID --attach` there starts the agent
        and reports to the board; the stop hook (Claude) or the notify hook (Codex) marks the job done.
        `secrets`: variables of `env` the window needs too (a reviewer token); the launch file is private and
        removed once the agent has started."""
        launch = launch_file(self.board.root, run['id'])
        keep = {k: v for k, v in env.items() if k.startswith('TANDEM_') or k in (secrets or [])}
        launch.write_text(json.dumps({'argv': argv, 'cwd': str(job.cwd), 'env': keep}), encoding='utf-8')
        launch.chmod(0o600)
        if not open_window(attach_command(run['id'], self.board.root), terminal):
            launch.unlink(missing_ok=True)
            return False
        started = self.board.update_run_if(
            run['id'],
            ('queued',),
            status='running',
            mode='terminal',
            cli=cli,
            pid=None,
            session_id=job.session_id if cli == 'claude' else '',
            cwd=str(job.cwd),
            model=job.model,
            prompt=job.prompt,
            log_path='',
            started_at=now(),
        )
        if started is None:  # cancelled meanwhile: `tandem run --attach` finds no launch file and exits
            launch.unlink(missing_ok=True)
            return True
        run = started
        if run['task_id']:
            self.event(run['task_id'], run, 'running')
        self.stop_if_paused(run)  # removes the launch file: the window's `tandem run --attach` starts nothing
        return True

    def finish_terminal(self, run: Run, code: int | None, result: str = '') -> None:
        """A session in a terminal window ended: done if the agent reported (moved the task), else failed."""
        run = self.board.get_run(run['id'])
        if run['status'] != 'running':
            return
        worktree = claude_worktree(run)
        if worktree:
            run = self.board.update_run(run['id'], cwd=str(worktree))
        if not result and run['cli'] == 'claude':
            result = agents.Claude.last_message(agents.Claude.transcript(run['session_id']))
        reported = True
        if run['task_id']:
            with contextlib.suppress(NotFoundError):
                reported = self.board.get_task(run['task_id'])['status'] != run['column_id']
        if reported:
            self.finish(run, 'done', result or tr('The session was closed.'), code)
        else:
            why = tr('The terminal window was closed before the agent reported.')
            self.finish(run, 'failed', f'{why}\n\n{result}' if result else why, code)
        launch_file(self.board.root, run['id']).unlink(missing_ok=True)

    # ---------- finishing ----------

    def reap(self) -> None:
        runs = self.board.list_runs(status='running', limit=100)
        for run in runs:
            try:
                self.reap_one(run)
                self.errors.pop(run['id'], None)
            except Exception as exc:  # logged in crashed(); the other runs must still finish
                errors = self.errors.get(run['id'], 0) + 1
                if errors < MAX_REAP_ERRORS and self.unfinished(run):
                    # the error may pass (a locked database): try again next tick, whether the agent works or ended
                    self.errors[run['id']] = errors
                    log.exception(
                        'run %s (task #%s): error %s of %s, retrying',
                        run['id'],
                        run['task_id'],
                        errors,
                        MAX_REAP_ERRORS,
                    )
                    continue
                self.errors.pop(run['id'], None)
                working = self.working(run)
                proc = self.procs.pop(run['id'], None)
                if working:  # never signal a pid whose process has ended: it may belong to someone else by now
                    self.stop_process(run, proc)
                self.crashed(run, exc, 'could not be finished')
        running = {run['id'] for run in runs}
        self.errors = {run_id: n for run_id, n in self.errors.items() if run_id in running}
        for run_id in [i for i in self.procs if i not in running]:
            # ended from another process (`tandem stop`, `tandem run --cancel`): collect the exit, no zombie left
            if self.procs[run_id].poll() is not None:
                self.procs.pop(run_id)

    def unfinished(self, run: Run) -> bool:
        """Whether no outcome was written for the run yet, so checking it again is safe."""
        try:
            return self.board.get_run(run['id'])['status'] == 'running'
        except sqlite3.Error:  # the board itself is failing (a locked database): assume nothing was written
            return True

    def working(self, run: Run) -> bool:
        """Whether the agent of a running run may still be at work."""
        proc = self.procs.get(run['id'])
        if proc is not None:
            return proc.poll() is None
        if run['mode'] == 'terminal' and not run['pid']:
            return age(run['started_at']) < TERMINAL_GRACE
        return alive(run['pid'], run['pid_started'])

    def reap_one(self, run: Run) -> None:
        # Codex announces its thread id in the first events
        sid = (
            ''
            if run['session_id'] or not run['log_path']
            else agents.session_id_from_log(run['cli'], Path(run['log_path']))
        )
        if sid:
            run = self.board.update_run(run['id'], session_id=sid)
        if run['mode'] == 'terminal':
            if alive(run['pid'], run['pid_started']) or (not run['pid'] and age(run['started_at']) < TERMINAL_GRACE):
                return  # working in its window, or the window is still opening
            self.finish_terminal(run, None)
            return
        proc = self.procs.get(run['id'])
        code = proc.poll() if proc else None
        if proc is not None and code is None:
            return
        if proc is None and alive(run['pid'], run['pid_started']):
            return  # started by an earlier server process and still working
        self.complete(run, code)
        self.procs.pop(run['id'], None)  # only now: a retry after an error still knows the process and its exit code

    def complete(self, run: Run, code: int | None) -> None:
        if run['log_path']:
            out = agents.adapter(run['cli']).read(Path(run['log_path']), run['session_id'])
        else:
            out = agents.Outcome('', None, True)
        if out.session_id and out.session_id != run['session_id']:
            run = self.board.update_run(run['id'], session_id=out.session_id)
        worktree = claude_worktree(run)
        if worktree:  # Claude Code keeps the session under the worktree's folder: resume it from there
            run = self.board.update_run(run['id'], cwd=str(worktree))
        ok = code in (0, None) and not out.is_error and bool(out.result)
        result = out.result or tr('The session ended without a result.')
        self.finish(run, 'done' if ok else 'failed', result, code, out.cost_usd)

    def finish(self, run: Run, state: str, result: str, code: int | None = None, cost: float | None = None) -> bool:
        """Record how the run ended and hand the task back if needed. Only the first caller does it: False if the
        run had already ended (cancelled from the board while the loop reaped it, or a hook finished it)."""
        ended = self.board.update_run_if(
            run['id'],
            ('queued', 'running'),
            status=state,
            result=result[:4000],
            exit_code=code,
            cost_usd=cost,
            finished_at=now(),
        )
        if ended is None:
            return False
        # a terminal window may go on after the agent reported: `tandem run --attach` drops the copy when it ends
        # (or sweep_copies() does, if closing the window killed it first)
        window_open = ended['mode'] == 'terminal' and alive(ended['pid'], ended['pid_started'])
        run = ended if window_open else self.drop_copy(ended)
        if not run['task_id']:
            return True
        try:
            task = self.board.get_task(run['task_id'])
        except NotFoundError:
            return True
        self.event(task['id'], run, state)
        if task['status'] == run['column_id'] and state not in ('cancelled', 'interrupted'):
            column = self.run_column(run)
            why = (
                tr('The agent session failed: {result}', result=result[:600])
                if state == 'failed'
                else tr('The agent session ended but did not move the task.')
            )
            self.give_up(task, column, why, run)
        return True

    def drop_copy(self, run: Run) -> Run:
        """Remove the throwaway worktree of a Codex session that must not change the code. Rules it wrote for the
        project (`.tandem/review.md`) go to the project folder; the session reopens from there."""
        cwd = Path(run['cwd']) if run.get('cwd') else None
        if cwd is None or cwd.parent != self.board.root / 'worktrees' or not cwd.name.endswith(COPY_SUFFIX):
            return run
        try:
            home = self.workdir(run['project'], run['component'])
            if home is None:
                return run
            if cwd.is_dir():
                agents.copy_rules(cwd, home)
                agents.drop_worktree(home, cwd)
            return self.board.update_run(run['id'], cwd=str(home))
        except Exception:  # the outcome is written already; a leftover folder must not fail the run
            log.exception('run %s: could not remove its worktree %s', run['id'], cwd)
            return run

    def sweep_copies(self) -> None:
        """Remove copies that a terminal window left behind: closing the window may kill `tandem run --attach`
        before it drops the copy, and by then the agent has reported, so the run has ended already."""
        for run in self.board.list_runs(limit=100):
            if (
                run['mode'] != 'terminal'
                or run['status'] in ('queued', 'running')
                or run['id'] in self.swept
                or not (run['cwd'] or '').endswith(COPY_SUFFIX)
                or alive(run['pid'], run['pid_started'])
            ):
                continue
            self.swept.add(run['id'])  # once: a copy that cannot be removed is logged, not retried every tick
            self.drop_copy(run)

    def crashed(self, run: Run, exc: Exception, what: str) -> None:
        """An unexpected error in the runner itself: log it and fail this run so the task does not hang."""
        log.exception('run %s (task #%s, %s) %s', run['id'], run['task_id'], run['kind'], what)
        error = f'{type(exc).__name__}: {exc}'
        why = tr('Internal error of the runner: {error}', error=error)
        try:
            current = self.board.get_run(run['id'])
            active = current['status'] in ('queued', 'running')
            if active:  # an error after finish() wrote the outcome must not overwrite it
                self.finish(current, 'failed', why)
            task = self.board.get_task(run['task_id']) if run['task_id'] else None
            if not task:
                return
            in_column = task['status'] == run['column_id']
            if active:  # finish() above handed back a task still in the run's column
                if not in_column:
                    self.give_up(task, col(task['status'], ''), why)
                return
            # The error hit finish() after it wrote the outcome. A task still in the run's column would hang: do what
            # finish() would have done, including the move to on_fail. A task that give_up() already moved to on_fail
            # may still be assigned to the agent: hand it back. A task that has moved on elsewhere (the agent did its
            # job) is left alone: the log is enough.
            column = self.run_column(run)
            if in_column:
                self.give_up(task, column, why, run)
            elif column['on_fail'] and task['status'] == column['on_fail'] and task['assignee'] != 'human':
                self.hand_back(task['id'])
            return
        except Exception:
            log.exception('run %s could not be marked failed', run['id'])
        # the last resort, each step on its own: the run must not stay active, the task must not look taken
        steps: list[tuple[str, Any]] = [
            ('mark the run failed', lambda: self.fail_if_active(run['id'], error)),
        ]
        if run['task_id']:
            steps += [
                ('comment on the task', lambda: self.note(run['task_id'], why)),
                ('assign the task to the human', lambda: self.hand_back(run['task_id'])),
            ]
        for what_step, step in steps:
            try:
                step()
            except Exception:
                log.exception('run %s: could not %s', run['id'], what_step)

    def run_column(self, run: Run) -> Column:
        try:
            return self.board.column(run['column_id'], run['project'])
        except ValueError:  # the column was removed from the workflow since the run was queued
            return col(run['column_id'], '')  # no role, no links: nowhere to send the task

    def fail_if_active(self, run_id: int, error: str) -> None:
        if self.board.get_run(run_id)['status'] in ('queued', 'running'):
            self.board.update_run(run_id, status='failed', result=error[:4000], finished_at=now())

    def hand_back(self, task_id: int) -> None:
        self.board.update_task(task_id, 'agent', SYSTEM_AUTHOR, assignee='human')

    def give_up(self, task: Task, column: Column, why: str, run: Run | None = None) -> None:
        cmd = resume_command(run, self.board.settings()['agent']['commands']) if run else ''
        body = why + (f'\n\n{tr("Open the session:")} `{cmd}`' if cmd else '')
        if column['on_fail'] and column['on_fail'] != task['status']:
            # the board's own fallback move: on_fail may equal next or on_changes, which agents may not use
            self.board.move(task['id'], column['on_fail'], 'agent', SYSTEM_AUTHOR, note=body, check_verdict=False)
        else:
            self.note(task['id'], body)
        self.board.update_task(task['id'], 'agent', SYSTEM_AUTHOR, assignee='human')

    def cancel(self, run_id: int) -> Run:
        with self._lock:
            run = self.board.get_run(run_id)
            if run['status'] == 'queued':
                cancelled = self.board.update_run_if(run_id, ('queued',), status='cancelled', finished_at=now())
                if cancelled is not None:
                    return cancelled
                run = self.board.get_run(run_id)  # another process (`tandem serve`) has just started it: stop it
            if run['status'] != 'running':
                return run
            # mark it first: `tandem run --attach` exits when its agent stops and must find the run already ended
            if self.finish(run, 'cancelled', tr('Cancelled by the human.')):
                self.stop_process(run, self.procs.pop(run_id, None))
            return self.board.get_run(run_id)

    # ---------- Stop all ----------

    def affected(self, project: str | None = None) -> dict[str, Any]:
        """What Stop all would touch: running and queued runs of one project, or of the whole board (None)."""
        runs = [r for r in self.active_runs() if project is None or r['project'] == project]
        by_project: dict[str, int] = {}
        for r in runs:
            by_project[r['project']] = by_project.get(r['project'], 0) + 1
        return {
            'running': sum(r['status'] == 'running' for r in runs),
            'queued': sum(r['status'] == 'queued' for r in runs),
            'projects': by_project,
            'paused': self.board.pause_state(),
        }

    def active_runs(self) -> list[Run]:
        return [*self.board.list_runs(status='running', limit=500), *self.board.list_runs(status='queued', limit=500)]

    def stop_all(self, project: str | None = None) -> dict[str, Any]:
        """Pause the queue (of one project or the whole board) and stop its running sessions with their processes.
        Queued runs stay queued until Resume; stopped ones are marked interrupted and are never restarted by the
        board on their own, so nothing is pushed or opened twice. Returns the stopped runs and the queued ones."""
        with self._lock:
            # the pause first: it is saved before any process is touched, so a crash halfway still keeps the queue
            # from starting anything, and recover() finishes the stopping after a restart
            self.board.set_paused(True, project)
            stopped = []
            for run in self.board.list_runs(status='running', limit=500):
                if project is not None and run['project'] != project:
                    continue
                if self.interrupt(run):
                    stopped.append(self.board.get_run(run['id']))
            queued = [r for r in self.board.list_runs(status='queued', limit=500) if project in (None, r['project'])]
            return {'stopped': stopped, 'queued': queued, 'paused': self.board.pause_state()}

    def resume(self, project: str | None = None) -> PauseState:
        """Let the queue start sessions again. Interrupted runs are not restarted: the human continues them."""
        with self._lock:
            return self.board.set_paused(False, project)

    def interrupt(self, run: Run) -> bool:
        """Stop one running session for Stop all; False if it had already ended."""
        why = tr('Stopped by the human (Stop all).')
        if not self.finish(run, 'interrupted', why):
            return False
        self.stop_process(run, self.procs.pop(run['id'], None))
        self.after_interrupt(self.board.get_run(run['id']))
        return True

    def after_interrupt(self, run: Run) -> None:
        """Write down what the stopped session left behind and how to continue it, on the run and on its task."""
        worktree = claude_worktree(run)
        if worktree:  # resume the Claude session from its worktree
            run = self.board.update_run(run['id'], cwd=str(worktree))
        text = interrupt_report(run, self.board, self.board.settings()['agent']['commands'])
        self.board.update_run(run['id'], result=text[:4000])
        if run['task_id']:
            with contextlib.suppress(NotFoundError):
                self.note(run['task_id'], text)

    def recover(self) -> None:
        """At start: Stop all may have been cut short by a crash. Sessions marked interrupted whose agent still runs
        are stopped now, so no agent goes on working (and pushing) after the human stopped it. Runs still running in
        a paused scope are the ones Stop all had not reached yet: launch() never starts a run there, so they are
        interrupted now."""
        for run in self.board.list_runs(status='running', limit=500):
            if not self.board.queue_paused(run['project']):
                continue
            log.warning('run %s still runs in a paused queue: stopping it now', run['id'])
            try:
                self.interrupt(run)
            except Exception:
                log.exception('run %s could not be stopped', run['id'])
        for run in self.board.list_runs(status='interrupted', limit=50):
            if not run['pid'] or not run['pid_started'] or not alive(run['pid'], run['pid_started']):
                continue  # without a start time the pid may belong to another process by now
            log.warning('run %s was stopped but its agent still runs: stopping it now', run['id'])
            try:
                self.stop_process(run, None)
                if run['result'] == tr('Stopped by the human (Stop all).'):  # the crash came before the report
                    self.after_interrupt(run)
            except Exception:
                log.exception('run %s could not be stopped', run['id'])

    def stop_process(self, run: Run, proc: subprocess.Popen[bytes] | None) -> None:
        """Stop the run's process with its children: the agent, or `tandem run --attach` with its agent.
        A process that ignores the stop signal is killed after STOP_GRACE seconds."""
        launch_file(self.board.root, run['id']).unlink(missing_ok=True)  # a window still opening finds nothing
        pid, started = run['pid'], run['pid_started']
        signalled = terminate_tree(pid, started)
        if not signalled and proc is not None and proc.poll() is None:
            proc.kill()
        if proc is not None:
            try:
                proc.wait(timeout=STOP_GRACE)  # no zombie left behind
                return
            except subprocess.TimeoutExpired:
                pass
        elif not signalled or wait_gone(pid, started, STOP_GRACE):
            return
        log.warning('run %s: the agent ignored the stop signal, killing it', run['id'])
        if not terminate_tree(pid, started, force=True) and proc is not None:
            proc.kill()
        if proc is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=STOP_GRACE)

    def note(self, task_id: int, text: str) -> None:
        self.board.comment(task_id, text, 'agent', SYSTEM_AUTHOR)

    def event(self, task_id: int, run: Run, state: str) -> None:
        data = {'run_id': run['id'], 'job': run['kind'], 'state': state, 'session_id': run['session_id']}
        self.board.log_event(task_id, 'run', 'agent', SYSTEM_AUTHOR, data=data)
