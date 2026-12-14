"""Stop all: stop running sessions, pause the queue, and continue safely after a stop or a crash."""

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import finish_run
from test_runner import agent, setup_board  # noqa: F401 -- `agent` is a fixture

from tandemboard import hooks
from tandemboard.cli import main
from tandemboard.context import task_brief
from tandemboard.db import Board
from tandemboard.proc import alive, start_time
from tandemboard.prompts import task_prompt
from tandemboard.runner import Runner, interrupt_report, leftovers, run_name
from tandemboard.workflow import preset

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='the fake agent is a POSIX script')


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch, agent: Path) -> Path:  # noqa: F811
    monkeypatch.setenv('FAKE_MODE', 'slow')
    monkeypatch.setenv('FAKE_SLEEP', '60')
    return agent


def start_work(runner: Runner, board: Board, project: str = 'shop') -> tuple[dict[str, Any], dict[str, Any]]:
    """A task in the work column of `project` with its session running."""
    t = board.create_task('a', 'human', 'me', project=project, status='todo')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['status'] == 'running', run
    return t, run


def work_board(board: Board, tmp_path: Path) -> Runner:
    runner = setup_board(board, tmp_path)
    board.update_settings({'columns': preset('ai', work=True)})
    other = tmp_path / 'blog'
    other.mkdir()
    board.link_dir(str(other), 'blog')
    board.update_settings({'agent': {'max_parallel': 1}})
    return runner


def test_stop_all_interrupts_sessions_and_pauses_the_queue(board: Board, tmp_path: Path, slow: Path) -> None:
    runner = work_board(board, tmp_path)
    t, run = start_work(runner, board)
    waiting = board.create_task('b', 'human', 'me', project='blog', status='todo')
    board.move(waiting['id'], 'in_progress', 'human', 'me')
    runner.tick()  # max_parallel 1: queued
    assert runner.affected() == {
        'running': 1,
        'queued': 1,
        'projects': {'shop': 1, 'blog': 1},
        'paused': {'board': False, 'projects': [], 'at': ''},
    }
    pid, started = run['pid'], run['pid_started']

    out = runner.stop_all()
    assert [r['id'] for r in out['stopped']] == [run['id']] and len(out['queued']) == 1
    assert not alive(pid, started)  # the agent and its process group are gone
    stopped = board.get_run(run['id'])
    assert stopped['status'] == 'interrupted' and 'Stop all' in stopped['result']
    task = board.get_task(t['id'])
    assert task['status'] == 'in_progress' and task['assignee'] == 'agent'  # not sent to on_fail, nothing to undo
    states = [e['data'].get('state') for e in board.detail(t['id'])['events'] if e['kind'] == 'run']
    assert states == ['running', 'interrupted']

    for _ in range(3):  # paused: nothing starts, the stopped one is not restarted
        runner.tick()
    queued = board.list_runs(task_id=waiting['id'])[0]
    assert queued['status'] == 'queued'
    assert len(board.list_runs(task_id=t['id'])) == 1

    runner.resume()
    runner.tick()
    assert board.get_run(queued['id'])['status'] == 'running'
    assert len(board.list_runs(task_id=t['id'])) == 1  # resume does not restart interrupted sessions
    runner.stop_all()


def test_stop_all_of_one_project_leaves_the_others(board: Board, tmp_path: Path, slow: Path) -> None:
    runner = work_board(board, tmp_path)
    board.update_settings({'agent': {'max_parallel': 3}})
    _, shop = start_work(runner, board, 'shop')
    _, blog = start_work(runner, board, 'blog')
    assert runner.affected('shop')['running'] == 1 and runner.affected()['running'] == 2

    out = runner.stop_all('shop')
    assert [r['id'] for r in out['stopped']] == [shop['id']]
    assert board.get_run(blog['id'])['status'] == 'running' and alive(blog['pid'], blog['pid_started'])
    assert board.queue_paused('shop') and not board.queue_paused('blog')

    t = board.create_task('c', 'human', 'me', project='shop', status='todo')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    assert board.list_runs(task_id=t['id'])[0]['status'] == 'queued'  # the event is kept, the run waits
    runner.resume('shop')
    runner.tick()
    assert board.list_runs(task_id=t['id'])[0]['status'] == 'running'
    runner.stop_all()
    assert board.pause_state()['board']


def test_after_a_restart_the_queue_stays_paused_and_nothing_runs_twice(
    board: Board, tmp_path: Path, slow: Path
) -> None:
    runner = work_board(board, tmp_path)
    t, _ = start_work(runner, board)
    runner.stop_all()

    restarted = Runner(Board())  # `tandem serve` started again
    for _ in range(3):
        restarted.tick()
    assert board.pause_state()['board']
    assert [r['status'] for r in board.list_runs(task_id=t['id'])] == ['interrupted']

    restarted.resume()
    restarted.tick()
    assert len(board.list_runs(task_id=t['id'])) == 1  # the move that started it is not replayed

    # the human continues on purpose: a new session, whose brief says what the stopped one left
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/3')
    restarted.queue_job(board.get_task(t['id']), board.column('in_progress', 'shop'))
    brief = task_brief(board, t['id'])
    assert 'interrupted' in brief and 'Stopped by the human (Stop all).' in brief
    restarted.stop_all()


def test_stop_from_another_process_while_a_run_starts(board: Board, tmp_path: Path, slow: Path) -> None:
    runner = work_board(board, tmp_path)
    start = runner.start_run

    def racing(run: dict[str, Any], settings: dict[str, Any]) -> None:
        # `tandem stop` in another process pauses the board after launch() checked, while the run is still queued
        Runner(board).stop_all()
        start(run, settings)

    runner.start_run = racing  # type: ignore[method-assign]
    t = board.create_task('a', 'human', 'me', project='shop', status='todo')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['status'] == 'interrupted', run
    assert not alive(run['pid'], run['pid_started'])
    assert not runner.procs


def test_crash_during_stop_all_is_finished_at_start(board: Board, tmp_path: Path) -> None:
    t = board.create_task('a', 'human', 'me', project='shop')
    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    late = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    try:
        board.set_paused(True)
        # Stop all had not reached this one yet: still running in the paused board
        other = board.create_task('b', 'human', 'me', project='blog')
        running = board.create_run('work', task_id=other['id'], project='blog', column_id='in_progress')
        board.update_run(running['id'], status='running', pid=late.pid, pid_started=start_time(late.pid))
        run = board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
        # the board marked it interrupted, then crashed before the agent was stopped
        board.update_run(
            run['id'],
            status='interrupted',
            pid=proc.pid,
            pid_started=start_time(proc.pid),
            result='Stopped by the human (Stop all).',
        )
        Runner(board).tick()
        assert proc.wait(timeout=10) is not None
        assert 'The board does not restart it' in board.get_run(run['id'])['result']
        assert late.wait(timeout=10) is not None
        assert board.get_run(running['id'])['status'] == 'interrupted'
    finally:
        for p in (proc, late):
            if p.poll() is None:
                p.kill()
                p.wait()


def git(cwd: Path, *args: str) -> None:
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)


def test_report_lists_unsent_changes_and_the_open_merge_request(board: Board, tmp_path: Path) -> None:
    t = board.create_task('a', 'human', 'me', project='shop')
    t = board.update_task(t['id'], 'human', 'me', mr_url='https://github.com/o/r/pull/9')
    run = board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
    wt = tmp_path / 'worktrees' / run_name(run)
    wt.mkdir(parents=True)
    git(wt, 'init', '-q', '-b', 'feature')
    git(wt, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'one')
    (wt / 'new.txt').write_text('x')
    assert leftovers(wt) == {'branch': 'feature', 'changed': 1, 'unpushed': 1}
    run = board.update_run(run['id'], cwd=str(wt), session_id='s1')
    text = interrupt_report(run, board)
    assert '1 changed file(s) not committed, 1 commit(s) not pushed' in text
    assert 'pull/9' in text and 'do not open another' in text and 'claude --resume s1' in text

    # a read-only job works in the human's own checkout: its changes are not reported as the agent's
    review = board.create_run('review', task_id=t['id'], project='shop', column_id='ai_review')
    review = board.update_run(review['id'], cwd=str(wt))
    assert 'not committed' not in interrupt_report(review, board)
    assert leftovers(tmp_path / 'nothing') == {}


def test_work_prompt_reuses_the_existing_merge_request(board: Board) -> None:
    t = board.create_task('a', 'human', 'me', project='shop')
    t = board.update_task(t['id'], 'human', 'me', mr_url='https://github.com/o/r/pull/9')
    column = board.column('in_progress', 'shop')
    assert 'do not open another one' in task_prompt('work', t, column, 'rules', '')
    fresh = board.create_task('b', 'human', 'me', project='shop')
    assert 'do not open another one' not in task_prompt('work', fresh, column, 'rules', '')


def test_pause_follows_a_renamed_project(board: Board) -> None:
    board.create_task('a', 'human', 'me', project='shop')
    board.set_paused(True, 'shop')
    board.rename_project('shop', 'store')
    assert board.pause_state()['projects'] == ['store']
    board.set_paused(True)
    board.set_paused(False)  # resuming the board resumes every project
    assert board.pause_state() == {'board': False, 'projects': [], 'at': ''}


def test_stop_hook_lets_an_interrupted_session_go(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    t = board.create_task('a', 'human', 'me', status='in_progress')
    run = board.create_run('work', task_id=t['id'], column_id='in_progress')
    board.update_run(run['id'], status='interrupted')
    monkeypatch.setenv('TANDEM_RUN_ID', str(run['id']))
    monkeypatch.setattr('sys.stdin', io.StringIO(''))
    assert hooks.stop() is None


def test_cli_stop_and_resume(board: Board, tmp_path: Path, slow: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = work_board(board, tmp_path)
    _, run = start_work(runner, board)
    main(['stop', '-p', 'all', '-y'])
    out = capsys.readouterr().out
    assert '1 running, 0 queued' in out and 'Stopped: 1' in out and 'tandem resume -p all' in out
    assert board.get_run(run['id'])['status'] == 'interrupted'
    main(['runs'])
    assert 'The queue is paused: the whole board' in capsys.readouterr().out
    main(['resume', '-p', 'all'])
    assert 'The queue goes on: the whole board' in capsys.readouterr().out
    assert not board.pause_state()['board']
    main(['stop', '-p', 'shop', '-y'])
    assert board.pause_state()['projects'] == ['shop']


def test_finished_run_is_not_touched(board: Board, tmp_path: Path, agent: Path) -> None:  # noqa: F811
    runner = work_board(board, tmp_path)
    t = board.create_task('a', 'human', 'me', project='shop', status='todo')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'done'
    assert runner.stop_all()['stopped'] == []
    assert board.get_run(run['id'])['status'] == 'done'
