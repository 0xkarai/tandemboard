import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import finish_run

from tandemboard import runner as runner_module
from tandemboard.db import Board
from tandemboard.prompts import find_rules
from tandemboard.runner import LOG_FILE, MAX_REAP_ERRORS, Runner, log, session_env, setup_logging
from tandemboard.workflow import TEMPLATES

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='the fake agent is a POSIX script')

FAKE = r"""#!{python}
import json, os, re, subprocess, sys
args = sys.argv[1:]
prompt = args[args.index('-p') + 1]
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps({{'args': [a for a in args if a != prompt], 'cwd': os.getcwd(), 'author': os.environ['TANDEM_AUTHOR']}}) + '\n')
def tandem(*a):
    subprocess.run([sys.executable, '-m', 'tandemboard.cli', *a], check=True, stdout=subprocess.DEVNULL)
task = re.search(r'task #(\d+)', prompt)
mode = os.environ.get('FAKE_MODE', 'ok')
if mode == 'slow':
    import time
    time.sleep(float(os.environ['FAKE_SLEEP']))
    mode = 'ok'
if mode == 'ok':
    if 'Job: AI code review' in prompt:
        tandem('review', task[1], 'changes' if os.environ.get('FAKE_VERDICT') == 'changes' else 'approve', '-m', 'summary')
    elif 'Job: address the AI review' in prompt or 'Job: implement' in prompt:
        tandem('move', task[1], 'next', '-m', 'done')
    elif 'Job: prioritize' in prompt:
        tandem('rank', '2', '1')
print(json.dumps({{'result': 'finished', 'total_cost_usd': 0.12, 'is_error': mode == 'error'}}))
"""


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / 'fake-claude'
    script.write_text(FAKE.format(python=sys.executable))
    script.chmod(0o755)
    log = tmp_path / 'calls.jsonl'
    monkeypatch.setenv('TANDEM_CLAUDE_BIN', str(script))
    monkeypatch.setenv('FAKE_LOG', str(log))
    monkeypatch.setenv('PYTHONPATH', str(Path(__file__).parent.parent))
    return log


@pytest.fixture
def runner_log(board: Board) -> Iterator[Path]:
    """The runner log of this board; its handlers are closed afterwards so later tests do not write to it."""
    yield setup_logging(board.root)
    for handler in list(log.handlers):
        if hasattr(handler, 'tandem_root'):
            log.removeHandler(handler)
            handler.close()


def setup_board(board: Board, tmp_path: Path) -> Runner:
    repo = tmp_path / 'repo'
    repo.mkdir()
    board.link_dir(str(repo), 'shop')
    board.update_settings({'columns': TEMPLATES['ai_review'], 'features': {'agent_jobs': True}})
    runner = Runner(board)
    runner.tick()  # sets the cursor: history is ignored
    return runner


def test_review_job_runs_when_task_enters_column(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['kind'] == 'review' and run['status'] == 'running'
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'done' and run['cost_usd'] == 0.12 and run['session_id']
    assert board.get_task(t['id'])['status'] == 'human_review'
    call = json.loads(agent.read_text().splitlines()[0])
    assert call['cwd'] == str((tmp_path / 'repo').resolve()) or call['cwd'].endswith('/repo')
    assert call['author'] == 'claude-review'
    assert 'dontAsk' in call['args'] and '--worktree' not in call['args']
    kinds = [e['data'].get('state') for e in board.detail(t['id'])['events'] if e['kind'] == 'run']
    assert kinds == ['running', 'done']


def test_jobs_follow_the_columns_of_the_task_project(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    board.update_settings({'columns': TEMPLATES['classic']})  # the board: no agent jobs
    board.update_settings({'columns': TEMPLATES['ai_review']}, project='shop')  # shop: its own flow with AI review
    other = board.create_task('b', 'agent', 'claude', project='blog', status='in_progress')
    board.move(other['id'], 'review', 'agent', 'claude')
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    assert board.list_runs(task_id=other['id']) == []
    run = board.list_runs(task_id=t['id'])[0]
    assert run['kind'] == 'review'
    run = finish_run(runner, board, run['id'])
    assert board.get_task(t['id'])['status'] == 'human_review'


def test_changes_go_to_rework_and_back_until_round_limit(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('FAKE_VERDICT', 'changes')
    runner = setup_board(board, tmp_path)
    board.update_settings({'agent': {'max_rounds': 1}})
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    for _ in range(4):  # review -> rework -> review -> (limit) blocked
        runner.tick()
        active = [r for r in board.list_runs(task_id=t['id']) if r['status'] in ('queued', 'running')]
        if active:
            finish_run(runner, board, active[0]['id'])
    runner.tick()
    kinds = [r['kind'] for r in reversed(board.list_runs(task_id=t['id']))]
    assert kinds == ['review', 'rework', 'review']
    task = board.get_task(t['id'])
    assert task['status'] == 'blocked' and task['assignee'] == 'human'
    assert board.list_tasks(inbox=True)[0]['inbox']['kind'] == 'dispute'
    rework_call = [json.loads(x) for x in agent.read_text().splitlines()][1]
    assert '--worktree' in rework_call['args'] and 'auto' in rework_call['args']


def test_review_without_mr_is_skipped(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    assert board.list_runs(task_id=t['id']) == []
    assert 'no merge request' in board.detail(t['id'])['events'][-1]['body']


def test_failed_session_moves_task_to_on_fail(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'error')
    runner = setup_board(board, tmp_path)
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'failed'
    task = board.detail(t['id'])
    assert task['task']['status'] == 'blocked'
    assert (
        'claude --resume' in task['events'][-2]['body']
        or 'claude --resume' in task['events'][-1]['body']
        or any('claude --resume' in e['body'] for e in task['events'])
    )


def test_failed_review_moves_to_on_fail_even_when_it_is_the_rework_column(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'error')
    runner = setup_board(board, tmp_path)
    columns = [dict(c, on_fail='rework') if c['id'] == 'ai_review' else c for c in TEMPLATES['ai_review']]
    board.update_settings({'columns': columns})
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'failed'
    task = board.get_task(t['id'])
    assert task['status'] == 'rework' and task['assignee'] == 'human'  # the verdict check does not stop the runner


def test_jobs_off_means_no_runs(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    board.update_settings({'features': {'agent_jobs': False}})
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://x.org/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    board.update_settings({'features': {'agent_jobs': True}})
    runner.tick()
    assert board.list_runs() == []


def test_prioritize_orders_the_column(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    board.create_task('first', 'human', 'me', project='shop', status='backlog')
    board.create_task('second', 'human', 'me', project='shop', status='backlog')
    run = runner.queue_prioritize('shop', 'backlog', 'bugs first')
    with pytest.raises(ValueError):
        runner.queue_prioritize('shop', 'backlog', '')
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'done'
    assert [t['id'] for t in board.list_tasks(status='backlog')] == [2, 1]
    call = json.loads(agent.read_text().splitlines()[0])
    assert call['args'][call['args'].index('--allowedTools') + 1 :][:4] == ['Read', 'Grep', 'Glob', 'Bash(tandem *)']


def test_prioritize_defaults_to_the_first_queue_column(board: Board, tmp_path: Path) -> None:
    runner = setup_board(board, tmp_path)
    assert board.first_queue('shop') == 'backlog'
    assert runner.queue_prioritize('shop')['column_id'] == 'backlog'
    with pytest.raises(ValueError):
        runner.queue_prioritize('blog', 'nowhere')


def test_start_job_queues_the_job_of_the_current_column(board: Board, tmp_path: Path) -> None:
    runner = setup_board(board, tmp_path)
    idle = board.create_task('idle', 'human', 'me', project='shop', status='todo')
    with pytest.raises(ValueError, match='has no agent job'):
        runner.start_job(idle['id'])
    t = board.create_task('a', 'agent', 'claude', project='shop', status='rework')
    run = runner.start_job(t['id'])
    assert (run['kind'], run['task_id'], run['column_id']) == ('rework', t['id'], 'rework')
    with pytest.raises(ValueError, match='already has an agent session'):
        runner.start_job(t['id'])


def test_session_env_is_a_fresh_agent_that_finds_tandem() -> None:
    env = session_env({'CLAUDECODE': '1', 'PATH': '/usr/bin', 'A': 'x'}, {'A': 'y'})
    assert 'CLAUDECODE' not in env and env['A'] == 'y'
    assert env['PATH'] == os.pathsep.join([str(Path(sys.argv[0]).resolve().parent), '/usr/bin'])


def test_missing_directory_fails_with_a_hint(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    t = board.create_task('a', 'agent', 'claude', project='nowhere', status='rework')
    run = runner.queue_job(t, board.column('rework'))
    runner.tick()
    run = board.get_run(run['id'])
    assert run['status'] == 'failed' and 'tandem project link nowhere' in run['result']


def test_broken_run_is_logged_and_does_not_block_others(
    board: Board, tmp_path: Path, agent: Path, runner_log: Path
) -> None:
    runner = setup_board(board, tmp_path)
    log_path = runner_log
    broken = board.create_task('broken', 'agent', 'claude', project='shop', status='rework')
    bad = board.create_run('rework', task_id=broken['id'], project='shop', column_id='removed_column')
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    bad = board.get_run(bad['id'])
    assert bad['status'] == 'failed' and 'Internal error of the runner' in bad['result']
    assert 'removed_column' in bad['result']
    assert board.get_task(broken['id'])['assignee'] == 'human'
    good = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert good['status'] == 'done'
    text = log_path.read_text(encoding='utf-8')
    assert log_path.name == LOG_FILE and f'run {bad["id"]}' in text and 'Traceback' in text


def test_error_while_finishing_one_run_does_not_stop_the_others(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = setup_board(board, tmp_path)
    first = board.create_task('first', 'agent', 'claude', project='shop', status='in_progress')
    second = board.create_task('second', 'agent', 'claude', project='shop', status='in_progress')
    for task in (first, second):
        board.update_task(task['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
        board.move(task['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    runs = {r['task_id']: r for r in board.list_runs()}
    complete = runner.complete

    def flaky(run: dict, code: int | None) -> None:
        if run['task_id'] == first['id']:
            raise RuntimeError('boom')
        complete(run, code)

    monkeypatch.setattr(runner, 'complete', flaky)
    assert finish_run(runner, board, runs[second['id']]['id'])['status'] == 'done'
    bad = finish_run(runner, board, runs[first['id']]['id'])
    assert bad['status'] == 'failed' and 'RuntimeError: boom' in bad['result']


def review_run(board: Board, runner: Runner, title: str = 'a') -> dict:
    t = board.create_task(title, 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    return board.list_runs(task_id=t['id'])[0]


def test_error_while_the_agent_works_is_retried(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'slow')
    monkeypatch.setenv('FAKE_SLEEP', '1')
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)
    proc = runner.procs[run['id']]
    reap_one = runner.reap_one
    calls = []

    def locked(r: dict) -> None:
        calls.append(r['id'])
        if len(calls) <= 2:
            raise sqlite3.OperationalError('database is locked')
        reap_one(r)

    monkeypatch.setattr(runner, 'reap_one', locked)
    runner.tick()
    runner.tick()
    assert board.get_run(run['id'])['status'] == 'running'
    assert runner.procs[run['id']] is proc and proc.poll() is None  # still tracked, the agent was not stopped
    assert finish_run(runner, board, run['id'])['status'] == 'done'
    assert 'retrying' in runner_log.read_text(encoding='utf-8')


def test_error_after_the_agent_ended_is_retried(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)
    proc = runner.procs[run['id']]
    proc.wait(timeout=30)  # the agent has finished and moved the task on
    complete = runner.complete
    calls = []

    def locked(r: dict, code: int | None) -> None:
        calls.append(code)
        if len(calls) == 1:
            raise sqlite3.OperationalError('database is locked')
        complete(r, code)

    monkeypatch.setattr(runner, 'complete', locked)
    runner.tick()
    assert board.get_run(run['id'])['status'] == 'running' and runner.procs[run['id']] is proc
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'done' and run['exit_code'] == 0 and calls == [0, 0]
    task = board.detail(run['task_id'])
    assert task['task']['status'] == 'human_review' and task['task']['assignee'] != 'human'
    assert not any('Internal error of the runner' in e['body'] for e in task['events'] if e['kind'] == 'comment')
    assert run['id'] not in runner.procs and run['id'] not in runner.errors


def test_error_after_the_outcome_keeps_a_task_that_moved_on(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)
    event = runner_module.run_event

    def locked(b: Board, task_id: int, r: dict, state: str) -> None:
        if state == 'done':
            raise sqlite3.OperationalError('database is locked')
        event(b, task_id, r, state)

    monkeypatch.setattr(runner_module, 'run_event', locked)
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'done'  # the outcome finish() wrote is kept
    detail = board.detail(run['task_id'])
    assert detail['task']['status'] == 'human_review' and detail['task']['assignee'] != 'human'
    assert not any('Internal error of the runner' in e['body'] for e in detail['events'] if e['kind'] == 'comment')
    assert 'database is locked' in runner_log.read_text(encoding='utf-8')


def test_error_after_the_outcome_still_moves_a_stuck_task_to_on_fail(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'idle')  # the session ends without moving the task
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)
    event = runner_module.run_event

    def locked(b: Board, task_id: int, r: dict, state: str) -> None:
        if state == 'done':
            raise sqlite3.OperationalError('database is locked')
        event(b, task_id, r, state)

    monkeypatch.setattr(runner_module, 'run_event', locked)
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'done'
    task = board.get_task(run['task_id'])
    assert task['status'] == 'blocked' and task['assignee'] == 'human'  # the column's on_fail, as finish() does


def test_task_moved_to_on_fail_is_handed_back_if_assigning_failed(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'error')
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)
    update_task = board.update_task
    calls = {'n': 0}

    def locked_once(task_id: int, *args: object, **changes: object) -> dict:
        if changes.get('assignee') == 'human' and not calls['n']:
            calls['n'] += 1
            raise sqlite3.OperationalError('database is locked')
        return update_task(task_id, *args, **changes)

    monkeypatch.setattr(board, 'update_task', locked_once)
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'failed' and calls['n'] == 1
    task = board.get_task(run['task_id'])
    assert task['status'] == 'blocked' and task['assignee'] == 'human'


def test_working_run_that_keeps_failing_is_stopped_then_failed(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'slow')
    monkeypatch.setenv('FAKE_SLEEP', '30')
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)
    proc = runner.procs[run['id']]

    def broken(r: dict) -> None:
        raise sqlite3.OperationalError('database is locked')

    monkeypatch.setattr(runner, 'reap_one', broken)
    for _ in range(MAX_REAP_ERRORS - 1):
        runner.tick()
    assert board.get_run(run['id'])['status'] == 'running'
    runner.tick()
    run = board.get_run(run['id'])
    assert run['status'] == 'failed' and 'database is locked' in run['result']
    assert proc.wait(timeout=5) is not None and run['id'] not in runner.procs  # the agent was stopped
    assert board.get_task(run['task_id'])['assignee'] == 'human'


def test_error_after_the_agent_started_stops_it(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'slow')
    monkeypatch.setenv('FAKE_SLEEP', '30')
    runner = setup_board(board, tmp_path)
    started: list[subprocess.Popen[bytes]] = []

    class Procs(dict):
        def __setitem__(self, key: int, proc: subprocess.Popen[bytes]) -> None:
            started.append(proc)
            super().__setitem__(key, proc)

    runner.procs = Procs()
    update_run_if = board.update_run_if

    def flaky(run_id: int, statuses: tuple[str, ...], **fields: object) -> dict | None:
        if fields.get('status') == 'running':
            raise sqlite3.OperationalError('database is locked')
        return update_run_if(run_id, statuses, **fields)

    monkeypatch.setattr(board, 'update_run_if', flaky)
    run = review_run(board, runner)
    assert run['status'] == 'failed' and 'database is locked' in run['result']
    assert len(started) == 1 and started[0].wait(timeout=5) is not None and not runner.procs


def test_failing_hand_back_still_gives_the_task_to_the_human(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, runner_log: Path
) -> None:
    monkeypatch.setenv('FAKE_MODE', 'quiet')  # finishes without moving the task: the runner hands it back
    runner = setup_board(board, tmp_path)
    run = review_run(board, runner)

    def broken(*args: object, **kwargs: object) -> None:
        raise ValueError('unknown column: removed')

    monkeypatch.setattr(runner_module, 'give_up', broken)
    run = finish_run(runner, board, run['id'])
    assert run['status'] == 'done'  # the outcome finish() wrote is kept
    detail = board.detail(run['task_id'])
    assert detail['task']['assignee'] == 'human'
    comments = [e['body'] for e in detail['events'] if e['kind'] == 'comment']
    assert any('Internal error of the runner' in body for body in comments)
    states = [e['data']['state'] for e in detail['events'] if e['kind'] == 'run']
    assert states.count('done') == 1 and 'failed' not in states


def test_find_rules(tmp_path: Path) -> None:
    assert find_rules('review', '', tmp_path) == ('', '')
    (tmp_path / '.claude' / 'skills' / 'review-mr').mkdir(parents=True)
    (tmp_path / '.claude' / 'skills' / 'review-mr' / 'SKILL.md').write_text('x')
    assert find_rules('review', '', tmp_path)[1] == '/review-mr'
    (tmp_path / '.tandem').mkdir()
    (tmp_path / '.tandem' / 'review.md').write_text('x')
    assert find_rules('review', '', tmp_path)[1] == '.tandem/review.md'
    assert find_rules('review', '/my-review', tmp_path)[1] == '/my-review'
    assert find_rules('rework', 'Always reply in threads.', tmp_path)[1] == 'inline'


def test_board_starts_the_agent_with_the_command_from_the_settings(
    board: Board, tmp_path: Path, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code behind an alias: the human sets the command it runs, the board starts sessions with it."""
    script = Path(os.environ['TANDEM_CLAUDE_BIN'])
    monkeypatch.delenv('TANDEM_CLAUDE_BIN')
    folder = tmp_path / 'my tools'
    folder.mkdir()
    moved = script.rename(folder / 'cc')
    runner = setup_board(board, tmp_path)
    board.update_settings({'agent': {'commands': {'claude': f"'{moved}'"}}})
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'done'
    assert json.loads(agent.read_text().splitlines()[0])['author'] == 'claude-review'


def test_missing_custom_command_fails_the_run_with_its_name(
    board: Board, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv('TANDEM_CLAUDE_BIN', raising=False)
    runner = setup_board(board, tmp_path)
    board.update_settings({'agent': {'commands': {'claude': '/nowhere/claude-wrapper --flag'}}})
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['status'] == 'failed' and '/nowhere/claude-wrapper' in run['result']


LONG_RULE = 'Проверяй миграции, тесты и обратную совместимость API без исключений. ' * 9


def test_long_rule_is_text_not_a_path(tmp_path: Path) -> None:
    assert len(LONG_RULE.encode()) > 1024
    for value in (LONG_RULE, 'review: ' + LONG_RULE, 'a/' + LONG_RULE, 'line\n' + LONG_RULE, 'nul\0byte'):
        how, source = find_rules('review', value, tmp_path)
        assert source == 'inline' and value.strip() in how
    assert find_rules('review', '/', tmp_path)[1] == 'inline'
    (tmp_path / 'RULES.md').write_text('x')
    assert find_rules('review', 'RULES.md', tmp_path)[1] == 'RULES.md'


def test_long_project_rule_starts_the_session(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    board.update_project_settings('shop', {'rules': {'review': LONG_RULE}})
    t = board.create_task('a', 'agent', 'claude', project='shop', status='in_progress')
    board.update_task(t['id'], 'agent', 'claude', mr_url='https://github.com/o/r/pull/1')
    board.move(t['id'], 'ai_review', 'agent', 'claude')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['status'] == 'running'
    assert finish_run(runner, board, run['id'])['status'] == 'done'
