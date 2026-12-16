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
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from tandemboard import agents, permissions, worktrees
from tandemboard.agents import Job
from tandemboard.context import task_brief
from tandemboard.db import Board, NotFoundError, now
from tandemboard.i18n import tr
from tandemboard.models import Column, PauseState, ProjectSettings, Run, Settings, Task
from tandemboard.proc import alive, start_time, terminate_tree, wait_gone
from tandemboard.prompts import SYSTEM, find_rules, prioritize_prompt, rules_block, task_prompt
from tandemboard.terminal import attach_command, open_window
from tandemboard.workflow import col
from tandemboard.worktrees import leftovers

SYSTEM_AUTHOR = 'tandem'
LOG_FILE = 'runner.log'
MAX_REAP_ERRORS = 5  # ticks in a row a run may fail to be checked or finished before the runner fails it
STOP_GRACE = 5.0  # seconds an agent gets to exit after Stop before it is killed
KEEP_WORKTREES = 7 * 24 * 3600  # seconds a finished session's worktree is kept for resuming it
SWEEP_EVERY = 3600  # seconds between looks for old worktrees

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


COPY_SUFFIX = '-copy'  # worktree names of read-only Codex sessions: removed when they end


def session_workdir(run: Run) -> Path | None:
    """Where the run's session really worked, if its CLI made its own worktree (Claude Code `--worktree`)."""
    if not run.get('cli'):
        return None
    return agents.adapter(run['cli']).workdir(run.get('cwd') or '', run_name(run))


@dataclass
class Plan:
    """What the settings decide for one run, resolved once before it starts."""

    cli: str
    command: list[str]
    model: str
    sessions: str  # background | terminal
    terminal: str
    budget_usd: float
    max_turns: int
    permission_mode: str
    allowed_tools: list[str]
    rules: dict[str, str]  # the project's rules per job
    cwd: Path | None  # the project's folder for the run's component
    accepted_gaps: list[str]  # limits the agent cannot keep that the human allowed anyway (permissions.GAPS)


def resolve_settings(
    run: Run,
    settings: Settings,
    project: ProjectSettings,
    cwd: Path | None,
    task_cli: str = '',
    column_cli: str = '',
) -> Plan:
    """Board settings overlaid with the project's, the agent the column's job names (`column_cli`) over both, and the
    agent a single task picked (`task_cli`) over everything. Raises LaunchError when the agent CLI is not installed."""
    agent = settings['agent']
    cli = task_cli or column_cli or project['cli'] or agent['cli']  # the task's own choice comes first
    custom = agent['commands'].get(cli, '')
    if not agents.available(cli, custom):
        name = agents.command(cli, custom)[0]
        raise agents.LaunchError(tr('{cli} is not installed or not on PATH.', cli=name))
    # a model setting belongs to the agent it was set for: a task that picked another agent skips it (default model)
    board_models = cli == agent['cli']
    project_model = project['model'] if cli == (project['cli'] or agent['cli']) else ''
    model = (agent['models'].get(run['kind']) if board_models else '') or project_model
    model = model or (agent['model'] if board_models else '')
    return Plan(
        cli=cli,
        command=agents.command(cli, custom),
        model=model,
        sessions=project['sessions'] or agent['sessions'],
        terminal=agent['terminal'],
        budget_usd=agent['max_budget_usd'],
        max_turns=agent['max_turns'],
        permission_mode=agent['permission_mode'],
        allowed_tools=project['allowed_tools'],
        rules=dict(project['rules']),
        cwd=cwd,
        accepted_gaps=list(agent['accepted_gaps']),
    )


def check_limits(board: Board, run: Run, plan: Plan) -> bool:
    """Whether the job must not change the code. Raises LaunchError when it needs a limit the agent CLI cannot
    enforce and the human has not decided yet: nothing starts before that."""
    access = run_column(board, run)['access']
    waiting = permissions.blocking(permissions.gaps(plan.cli, run['kind'], access), plan.accepted_gaps)
    if waiting:
        why = ' '.join(tr(permissions.GAPS[g]) for g in waiting)
        raise agents.LaunchError(tr('Not started: {why} Decide in Settings → Agents.', why=why))
    return permissions.is_read_only(run['kind'], access)


def build_job(board: Board, run: Run, plan: Plan, read_only: bool = False) -> Job:
    """The prompt and everything else the agent gets for this run. Raises LaunchError when a task's project has
    no folder to work in."""
    column = board.column(run['column_id'], run['project'])
    cwd = plan.cwd
    if run['kind'] == 'prioritize':
        rules, _ = find_rules('prioritize', plan.rules['prioritize'], cwd)
        label = board.status_label(column['id'], run['project'])
        prompt = prioritize_prompt(run['project'], column, label, run['extra'], rules)
        cwd = cwd or board.root
        write = False
    else:
        task = board.get_task(run['task_id']) if run['task_id'] else None
        if task is None or cwd is None:
            hint = f'tandem project link {shlex.quote(run["project"] or "NAME")} <dir>'
            raise agents.LaunchError(tr('No directory is linked to this project. Link one: {hint}', hint=hint))
        configured = column['instructions'] if run['kind'] == 'custom' else plan.rules[run['kind']]
        rules = rules_block(run['kind'], configured, cwd)
        prompt = task_prompt(run['kind'], task, column, rules, column['on_fail'], task_brief(board, task['id']))
        write = run['kind'] in ('work', 'rework') or (run['kind'] == 'custom' and column['access'] == 'write')
    return Job(
        kind=run['kind'],
        prompt=prompt,
        system=SYSTEM,
        cwd=cwd,
        session_id=agents.adapter(plan.cli).new_session_id(),
        name=f'tandem #{run["task_id"]} {run["kind"]}' if run['task_id'] else f'tandem {run["kind"]}',
        write=write,
        model=plan.model,
        budget_usd=plan.budget_usd,
        extra_tools=plan.allowed_tools,
        worktree=run_name(run) if run['task_id'] and write else '',
        copy=run_name(run) + COPY_SUFFIX if read_only and cwd != board.root else '',
        home=board.root,
        settings={'_permission_mode': plan.permission_mode},
        command=plan.command,
        log=board.root / 'runs' / f'{run["id"]}.log',
        max_turns=plan.max_turns,
    )


def build_env(root: Path, run: Run, cli: str, read_only: bool = False) -> dict[str, str]:
    """The environment of a session: the board, the run and the author for `tandem`, and `tandem` on PATH.
    The reviewer tokens never reach a session; one that must not push gets them as its gh/glab login."""
    env = session_env(
        os.environ,
        {
            'TANDEM_HOME': str(root),
            'TANDEM_AUTHOR': f'{cli}-{run["kind"]}',
            'TANDEM_RUN_ID': str(run['id']),
            'TANDEM_PROJECT': run['project'],
            'TANDEM_COMPONENT': run['component'],
        },
    )
    for key in permissions.REVIEW_TOKENS:
        env.pop(key, None)
    if read_only:
        env.update(permissions.review_env())
    return env


def started_fields(job: Job, cli: str) -> dict[str, Any]:
    """What a run records when its session starts, in the background or in a terminal window."""
    return {
        'status': 'running',
        'cli': cli,
        'session_id': job.session_id,
        'cwd': str(job.cwd),
        'model': job.model,
        'prompt': job.prompt,
        'started_at': now(),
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


def note(board: Board, task_id: int, text: str) -> None:
    board.comment(task_id, text, 'agent', SYSTEM_AUTHOR)


def run_event(board: Board, task_id: int, run: Run, state: str) -> None:
    data = {'run_id': run['id'], 'job': run['kind'], 'state': state, 'session_id': run['session_id']}
    board.log_event(task_id, 'run', 'agent', SYSTEM_AUTHOR, data=data)


def run_column(board: Board, run: Run) -> Column:
    try:
        return board.column(run['column_id'], run['project'])
    except ValueError:  # the column was removed from the workflow since the run was queued
        return col(run['column_id'], '')  # no role, no links: nowhere to send the task


def hand_back(board: Board, task_id: int) -> None:
    board.update_task(task_id, 'agent', SYSTEM_AUTHOR, assignee='human')


def give_up(board: Board, task: Task, column: Column, why: str, run: Run | None = None) -> None:
    cmd = resume_command(run, board.settings()['agent']['commands']) if run else ''
    body = why + (f'\n\n{tr("Open the session:")} `{cmd}`' if cmd else '')
    if column['on_fail'] and column['on_fail'] != task['status']:
        # the board's own fallback move: on_fail may equal next or on_changes, which agents may not use
        board.move(task['id'], column['on_fail'], 'agent', SYSTEM_AUTHOR, note=body, check_verdict=False)
    else:
        note(board, task['id'], body)
    hand_back(board, task['id'])


def project_dir(board: Board, project: str, component: str) -> Path | None:
    """The linked folder of a project for a component (the project's main one when the component has none)."""
    links = [d for d in board.project_dirs() if d['project'] == project and Path(d['path']).is_dir()]
    for want in (component, ''):
        for link in links:
            if link['component'] == want:
                return Path(link['path'])
    return Path(links[0]['path']) if links else None


def drop_copy(board: Board, run: Run) -> Run:
    """Remove the throwaway worktree of a Codex session that must not change the code. Rules it wrote for the
    project (`.tandem/review.md`) go to the project folder; the session reopens from there."""
    cwd = Path(run['cwd']) if run.get('cwd') else None
    if cwd is None or cwd.parent != board.root / worktrees.FOLDER or not cwd.name.endswith(COPY_SUFFIX):
        return run
    try:
        home = project_dir(board, run['project'], run['component'])
        if home is None:
            return run
        if cwd.is_dir():
            worktrees.copy_rules(cwd, home)
            worktrees.drop(home, cwd)
        return board.update_run(run['id'], cwd=str(home))
    except Exception:  # the outcome is written already; a leftover folder must not fail the run
        log.exception('run %s: could not remove its worktree %s', run['id'], cwd)
        return run


def finish(board: Board, run: Run, state: str, result: str, code: int | None = None, cost: float | None = None) -> bool:
    """Record how the run ended and hand the task back if needed. Only the first caller does it: False if the
    run had already ended (cancelled from the board while the loop reaped it, or a hook finished it)."""
    ended = board.update_run_if(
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
    # (or Runner.sweep_copies() does, if closing the window killed it first)
    window_open = ended['mode'] == 'terminal' and alive(ended['pid'], ended['pid_started'])
    run = ended if window_open else drop_copy(board, ended)
    if not run['task_id']:
        return True
    try:
        task = board.get_task(run['task_id'])
    except NotFoundError:
        return True
    run_event(board, task['id'], run, state)
    if task['status'] == run['column_id'] and state not in ('cancelled', 'interrupted'):
        why = (
            tr('The agent session failed: {result}', result=result[:600])
            if state == 'failed'
            else tr('The agent session ended but did not move the task.')
        )
        give_up(board, task, run_column(board, run), why, run)
    return True


def finish_terminal(board: Board, run: Run, code: int | None, result: str = '') -> None:
    """A session in a terminal window ended: done if the agent reported (moved the task), else failed.
    Called by `tandem run --attach` and the hooks as well as by the runner."""
    run = board.get_run(run['id'])
    if run['status'] != 'running':
        return
    worktree = session_workdir(run)
    if worktree:
        run = board.update_run(run['id'], cwd=str(worktree))
    if not result and run['cli']:
        result = agents.adapter(run['cli']).last_message(run)
    reported = True
    if run['task_id']:
        with contextlib.suppress(NotFoundError):
            reported = board.get_task(run['task_id'])['status'] != run['column_id']
    if reported:
        finish(board, run, 'done', result or tr('The session was closed.'), code)
    else:
        why = tr('The terminal window was closed before the agent reported.')
        finish(board, run, 'failed', f'{why}\n\n{result}' if result else why, code)
    launch_file(board.root, run['id']).unlink(missing_ok=True)


class Runner:
    def __init__(self, board: Board, interval: float = 3.0) -> None:
        self.board = board
        self.interval = interval
        self.procs: dict[int, subprocess.Popen[bytes]] = {}
        self.deferred: dict[int, dict[str, Any]] = {}  # status events of tasks whose previous session still runs
        self.errors: dict[int, int] = {}  # consecutive reap errors per running run, see MAX_REAP_ERRORS
        self.copies_swept: set[int] = set()  # finished runs whose leftover copy sweep_copies() tried to remove
        self._stop = threading.Event()
        # tick, cancel and queue_* take it, so the board and the background loop never act on a run at once;
        # update_run_if guards the same against other processes (hooks, `tandem run --cancel`)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._recovered = False  # recover() ran in this process
        self._swept_at: float | None = None  # when sweep_worktrees() last ran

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
        # outside the lock: the first sweep of many worktrees takes a while, Stop and cancel must not wait for it
        if self._swept_at is None or time.monotonic() - self._swept_at >= SWEEP_EVERY:
            self._swept_at = time.monotonic()
            try:
                self.sweep_worktrees()
            except Exception:  # tidying up must never stop the queue
                log.exception('old worktrees could not be removed')

    def worktree_folders(self) -> list[tuple[Path, str]]:
        """Where sessions' worktrees are kept, with the CLI that keeps them there ('' for any): the board's own
        folder, and each CLI's own folder in every linked project directory (Claude Code's `.claude/worktrees`)."""
        folders: list[tuple[Path, str]] = [(self.board.root / worktrees.FOLDER, '')]
        for link in self.board.project_dirs():
            for cli, adapter in agents.ADAPTERS.items():
                own = adapter.worktrees_dir(Path(link['path']))
                if own is not None and (own, cli) not in folders:
                    folders.append((own, cli))
        return folders

    def sweep_worktrees(self) -> list[Path]:
        """Remove sessions' git worktrees (the board's own and those a CLI made itself, like `claude --worktree`)
        whose run ended more than KEEP_WORKTREES seconds ago, if everything in them is committed and pushed. Their
        branches stay; a worktree with changes, or one no board run is named after, is kept for the human.
        Returns the removed ones."""
        removed: list[Path] = []
        for folder, cli in self.worktree_folders():
            for path in sorted(folder.iterdir()) if folder.is_dir() else []:
                if path.is_dir() and self._sweep_one(path, folder, cli):
                    removed.append(path)
        return removed

    def _sweep_one(self, path: Path, folder: Path, cli: str) -> bool:
        run_id = worktrees.run_id_of(path)
        if run_id is None:
            return False
        try:
            run = self.board.get_run(run_id)
        except NotFoundError:
            return False
        if path.name != run_name(run) or (
            cli and (run['cli'] or 'claude') != cli
        ):  # a human's own worktree, or another board's
            return False
        if run['status'] in ('queued', 'running') or age(run['finished_at']) < KEEP_WORKTREES:
            return False
        main = worktrees.remove_if_clean(path, folder)
        if main is None:
            return False
        log.info('run %s: removed its worktree %s, nothing was left unsent', run_id, path)
        with self._lock:  # the session can still be resumed from the repository itself
            if self.board.get_run(run_id)['cwd'] == str(path):
                self.board.update_run(run_id, cwd=str(main))
        return True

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
        return project_dir(self.board, project, component)

    def start_run(self, run: Run, settings: Settings) -> None:
        """Start one queued run: resolve its settings, check its limits, build the job, get the agent ready, start
        the process."""
        try:
            plan = resolve_settings(
                run,
                settings,
                self.board.project_settings(run['project']),
                self.workdir(run['project'], run['component']),
                self.board.get_task(run['task_id'])['cli'] if run['task_id'] else '',
                self.run_column(run).get('agent', ''),
            )
            read_only = check_limits(self.board, run, plan)
            job = build_job(self.board, run, plan, read_only)
            adapter = agents.adapter(plan.cli)
            adapter.prepare(job)
        except agents.LaunchError as exc:
            self.finish(run, 'failed', str(exc))
            return
        env = build_env(self.board.root, run, plan.cli, read_only)
        secrets = list(permissions.review_env()) if read_only else []  # the reviewer token the window needs too
        if plan.sessions == 'terminal' and run['task_id']:
            argv = adapter.argv(job, interactive=True)
            if self.start_in_terminal(run, job, plan.cli, argv, env, plan.terminal, secrets):
                return
            self.note(run['task_id'], tr('No terminal window could be opened: the session runs in the background.'))
        self.spawn(run, job, plan.cli, adapter.argv(job), env)

    def spawn(self, run: Run, job: Job, cli: str, argv: list[str], env: dict[str, str]) -> None:
        """Start a headless session with its events going to the run log, and mark the run running."""
        assert job.log is not None
        job.log.parent.mkdir(parents=True, exist_ok=True)
        try:
            with job.log.open('wb') as log_file:
                proc = subprocess.Popen(  # argv is built by the adapter; the prompt is a single argument, no shell
                    argv,
                    cwd=job.cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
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
            **started_fields(job, cli),
            pid=proc.pid,
            pid_started=start_time(proc.pid),
            log_path=str(job.log),
        )
        if started is None:  # cancelled from another process while it was starting
            self.stop_process({**run, 'pid': proc.pid, 'pid_started': ''}, self.procs.pop(run['id'], proc))
            return
        run = started
        if run['task_id']:
            self.event(run['task_id'], run, 'running')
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
        launch.parent.mkdir(parents=True, exist_ok=True)
        launch.write_text(json.dumps({'argv': argv, 'cwd': str(job.cwd), 'env': keep}), encoding='utf-8')
        launch.chmod(0o600)
        if not open_window(attach_command(run['id'], self.board.root), terminal):
            launch.unlink(missing_ok=True)
            return False
        started = self.board.update_run_if(
            run['id'], ('queued',), **started_fields(job, cli), mode='terminal', pid=None, log_path=''
        )
        if started is None:  # cancelled meanwhile: `tandem run --attach` finds no launch file and exits
            launch.unlink(missing_ok=True)
            return True
        run = started
        if run['task_id']:
            self.event(run['task_id'], run, 'running')
        self.stop_if_paused(run)  # removes the launch file: the window's `tandem run --attach` starts nothing
        return True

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
            else agents.adapter(run['cli']).session_id_from_log(Path(run['log_path']))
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
        worktree = session_workdir(run)
        if worktree:  # Claude Code keeps the session under the worktree's folder: resume it from there
            run = self.board.update_run(run['id'], cwd=str(worktree))
        ok = code in (0, None) and not out.is_error and bool(out.result)
        result = out.result or tr('The session ended without a result.')
        self.finish(run, 'done' if ok else 'failed', result, code, out.cost_usd)

    def drop_copy(self, run: Run) -> Run:
        return drop_copy(self.board, run)

    def sweep_copies(self) -> None:
        """Remove copies that a terminal window left behind: closing the window may kill `tandem run --attach`
        before it drops the copy, and by then the agent has reported, so the run has ended already."""
        for run in self.board.list_runs(limit=100):
            if (
                run['mode'] != 'terminal'
                or run['status'] in ('queued', 'running')
                or run['id'] in self.copies_swept
                or not (run['cwd'] or '').endswith(COPY_SUFFIX)
                or alive(run['pid'], run['pid_started'])
            ):
                continue
            self.copies_swept.add(run['id'])  # once: a copy that cannot be removed is logged, not retried every tick
            drop_copy(self.board, run)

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

    def fail_if_active(self, run_id: int, error: str) -> None:
        if self.board.get_run(run_id)['status'] in ('queued', 'running'):
            self.board.update_run(run_id, status='failed', result=error[:4000], finished_at=now())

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
        worktree = session_workdir(run)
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

    # ---------- finishing (see the functions of the same names) ----------

    def finish(self, run: Run, state: str, result: str, code: int | None = None, cost: float | None = None) -> bool:
        return finish(self.board, run, state, result, code, cost)

    def finish_terminal(self, run: Run, code: int | None, result: str = '') -> None:
        finish_terminal(self.board, run, code, result)

    def give_up(self, task: Task, column: Column, why: str, run: Run | None = None) -> None:
        give_up(self.board, task, column, why, run)

    def run_column(self, run: Run) -> Column:
        return run_column(self.board, run)

    def hand_back(self, task_id: int) -> None:
        hand_back(self.board, task_id)

    def note(self, task_id: int, text: str) -> None:
        note(self.board, task_id, text)

    def event(self, task_id: int, run: Run, state: str) -> None:
        run_event(self.board, task_id, run, state)
