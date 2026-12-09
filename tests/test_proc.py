"""Process checks and stopping: these run on Linux, macOS and Windows in CI."""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator

import pytest

from tandemboard import attach, proc
from tandemboard import runner as runner_module
from tandemboard.db import Board
from tandemboard.runner import Runner
from tandemboard.workflow import TEMPLATES

SLEEP = [sys.executable, '-c', 'import time; time.sleep(60)']
TREE_SCRIPT = (
    'import subprocess, sys, time\n'
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    'print(child.pid, flush=True)\n'
    'time.sleep(60)\n'
)
TREE = [sys.executable, '-c', TREE_SCRIPT]


def spawn(argv: list[str], **kw: object) -> subprocess.Popen[str]:
    return subprocess.Popen(argv, start_new_session=os.name != 'nt', text=True, **kw)  # type: ignore[call-overload]


def gone(pid: int, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not proc.alive(pid):
            return True
        time.sleep(0.1)
    return False


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    # a stopped process the test itself started stays a zombie (alive) until the test reaps it
    monkeypatch.setattr(runner_module, 'STOP_GRACE', 0.5)


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[str]]:
    p = spawn(SLEEP)
    yield p
    if p.poll() is None:
        p.kill()
    p.wait()


def test_alive_does_not_touch_the_process(sleeper: subprocess.Popen[str]) -> None:
    for _ in range(5):  # on Windows os.kill(pid, 0) would have killed it
        assert proc.alive(sleeper.pid)
    time.sleep(0.2)
    assert sleeper.poll() is None


def test_alive_for_missing_processes(sleeper: subprocess.Popen[str]) -> None:
    assert not proc.alive(None) and not proc.alive(0) and not proc.alive(-1)
    sleeper.kill()
    sleeper.wait()
    assert not proc.alive(sleeper.pid)
    assert not proc.terminate_tree(sleeper.pid)


def test_start_time_guards_against_pid_reuse(sleeper: subprocess.Popen[str]) -> None:
    started = proc.start_time(sleeper.pid)
    assert started and proc.start_time(sleeper.pid) == started
    assert started != proc.start_time(os.getpid())
    assert proc.alive(sleeper.pid, started)
    assert not proc.alive(sleeper.pid, 'another process')  # the pid was reused by someone else
    assert not proc.terminate_tree(sleeper.pid, 'another process')
    assert sleeper.poll() is None


def test_terminate_tree_stops_children() -> None:
    parent = spawn(TREE, stdout=subprocess.PIPE)
    try:
        assert parent.stdout is not None
        child = int(parent.stdout.readline())
        assert proc.alive(child)
        assert proc.terminate_tree(parent.pid, proc.start_time(parent.pid))
        parent.wait(timeout=10)
        assert gone(child)
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.wait()


# ---------- the runner ----------


def running_run(board: Board, pid: int | None = None) -> tuple[Runner, dict]:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    task = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    run = board.create_run('work', task_id=task['id'], project='shop', column_id='in_progress')
    run = board.update_run(run['id'], status='running', pid=pid, pid_started=proc.start_time(pid))
    return Runner(board), run


def run_events(board: Board, task_id: int) -> list[dict]:
    return [e for e in board.detail(task_id)['events'] if e['kind'] == 'run']


def test_a_run_is_finished_once(board: Board) -> None:
    runner, run = running_run(board)
    assert runner.finish(run, 'failed', 'boom')
    assert not runner.finish(run, 'done', 'late')  # the board and the loop both got here
    run = board.get_run(run['id'])
    assert run['status'] == 'failed' and run['result'] == 'boom'
    assert len(run_events(board, run['task_id'])) == 1
    assert runner.cancel(run['id'])['status'] == 'failed'


def test_cancel_stops_the_process_and_hands_the_task_back_once(board: Board, sleeper: subprocess.Popen[str]) -> None:
    runner, run = running_run(board, sleeper.pid)
    run = runner.cancel(run['id'])
    assert run['status'] == 'cancelled'
    sleeper.wait(timeout=10)
    runner.reap()  # the loop sees the process gone: nothing more happens
    assert board.get_run(run['id'])['status'] == 'cancelled'
    assert [e['data']['state'] for e in run_events(board, run['task_id'])] == ['cancelled']


def test_reap_keeps_a_live_process_of_an_earlier_server(board: Board, sleeper: subprocess.Popen[str]) -> None:
    runner, run = running_run(board, sleeper.pid)
    runner.reap()
    assert board.get_run(run['id'])['status'] == 'running'
    assert sleeper.poll() is None  # checking it did not kill it
    board.update_run(run['id'], pid_started='another process')  # the pid now belongs to someone else
    runner.reap()
    assert board.get_run(run['id'])['status'] != 'running'


def test_cancel_of_a_queued_run(board: Board) -> None:
    runner, run = running_run(board)
    board.update_run(run['id'], status='queued')
    assert runner.cancel(run['id'])['status'] == 'cancelled'
    assert run_events(board, run['task_id']) == []


# ---------- review fixes: force kill, cancel racing with start ----------

STUBBORN = [
    sys.executable,
    '-c',
    'import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint("ready", flush=True)\ntime.sleep(60)\n',
]


def stubborn() -> subprocess.Popen[str]:
    p = spawn(STUBBORN, stdout=subprocess.PIPE)
    assert p.stdout is not None and p.stdout.readline().strip() == 'ready'  # SIGTERM is ignored from now on
    return p


@pytest.mark.parametrize('own_child', [True, False])
def test_stop_kills_an_agent_that_ignores_sigterm(board: Board, own_child: bool) -> None:
    p = stubborn()
    try:
        runner, run = running_run(board, p.pid)
        if own_child:
            runner.procs[run['id']] = p  # started by this server; otherwise by an earlier one
        assert runner.cancel(run['id'])['status'] == 'cancelled'
        if not own_child:
            p.wait(timeout=10)  # reap the zombie the test owns
        assert p.poll() is not None
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()


def test_cancel_stops_a_run_another_process_has_just_started(
    board: Board, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen[str]
) -> None:
    runner, run = running_run(board)
    board.update_run(run['id'], status='queued')
    update_run_if = board.update_run_if

    def started_meanwhile(run_id: int, statuses: tuple[str, ...], **cols: object) -> dict | None:
        if cols.get('status') == 'cancelled' and statuses == ('queued',):  # `tandem serve` claims it first
            board.update_run(run_id, status='running', pid=sleeper.pid, pid_started=proc.start_time(sleeper.pid))
        return update_run_if(run_id, statuses, **cols)

    monkeypatch.setattr(board, 'update_run_if', started_meanwhile)
    assert runner.cancel(run['id'])['status'] == 'cancelled'
    sleeper.wait(timeout=10)


def test_attach_kills_an_agent_that_ignores_stop() -> None:
    p = stubborn()
    try:
        stopping = threading.Event()
        stopping.set()
        p.terminate()
        started = time.monotonic()
        attach.wait_child(p, stopping, grace=0.5)  # type: ignore[arg-type]
        assert time.monotonic() - started < 10
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
