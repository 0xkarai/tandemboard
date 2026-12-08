import json
import os
import sys
import time
from pathlib import Path

import pytest

from tandemboard.db import Board
from tandemboard.prompts import find_rules
from tandemboard.runner import LOG_FILE, Runner, setup_logging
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


def wait(runner: Runner, board: Board, run_id: int) -> dict:
    for _ in range(100):
        runner.tick()
        run = board.get_run(run_id)
        if run['status'] not in ('queued', 'running'):
            return run
        time.sleep(0.1)
    raise AssertionError('run did not finish')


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
    run = wait(runner, board, run['id'])
    assert run['status'] == 'done' and run['cost_usd'] == 0.12 and run['session_id']
    assert board.get_task(t['id'])['status'] == 'human_review'
    call = json.loads(agent.read_text().splitlines()[0])
    assert call['cwd'] == str((tmp_path / 'repo').resolve()) or call['cwd'].endswith('/repo')
    assert call['author'] == 'claude-review'
    assert 'dontAsk' in call['args'] and '--worktree' not in call['args']
    kinds = [e['data'].get('state') for e in board.detail(t['id'])['events'] if e['kind'] == 'run']
    assert kinds == ['running', 'done']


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
            wait(runner, board, active[0]['id'])
    runner.tick()
    kinds = [r['kind'] for r in reversed(board.list_runs(task_id=t['id']))]
    assert kinds == ['review', 'rework', 'review']
    task = board.get_task(t['id'])
    assert task['status'] == 'blocked' and task['assignee'] == 'human'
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
    run = wait(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'failed'
    task = board.detail(t['id'])
    assert task['task']['status'] == 'blocked'
    assert (
        'claude --resume' in task['events'][-2]['body']
        or 'claude --resume' in task['events'][-1]['body']
        or any('claude --resume' in e['body'] for e in task['events'])
    )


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
    run = wait(runner, board, run['id'])
    assert run['status'] == 'done'
    assert [t['id'] for t in board.list_tasks(status='backlog')] == [2, 1]
    call = json.loads(agent.read_text().splitlines()[0])
    assert call['args'][call['args'].index('--allowedTools') + 1 :][:4] == ['Read', 'Grep', 'Glob', 'Bash(tandem *)']


def test_missing_directory_fails_with_a_hint(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    t = board.create_task('a', 'agent', 'claude', project='nowhere', status='rework')
    run = runner.queue_job(t, board.column('rework'))
    runner.tick()
    run = board.get_run(run['id'])
    assert run['status'] == 'failed' and 'tandem project link nowhere' in run['result']


def test_broken_run_is_logged_and_does_not_block_others(board: Board, tmp_path: Path, agent: Path) -> None:
    runner = setup_board(board, tmp_path)
    log_path = setup_logging(board.root)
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
    good = wait(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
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
    assert wait(runner, board, runs[second['id']]['id'])['status'] == 'done'
    bad = wait(runner, board, runs[first['id']]['id'])
    assert bad['status'] == 'failed' and 'RuntimeError: boom' in bad['result']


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
