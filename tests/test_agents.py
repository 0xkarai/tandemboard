import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tandemboard import agents, hooks
from tandemboard.agents import Codex, Job
from tandemboard.context import board_digest, task_brief
from tandemboard.db import Board
from tandemboard.runner import Runner, resume_command
from tandemboard.workflow import TEMPLATES, normalize_columns

FAKE_CODEX = r"""#!{python}
import json, os, re, subprocess, sys
args = sys.argv[1:]
prompt = args[-1]
out = args[args.index('-o') + 1]
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps({{'args': args[:-1], 'cwd': os.getcwd(), 'author': os.environ['TANDEM_AUTHOR'],
                        'branch': subprocess.run(['git', 'branch', '--show-current'], capture_output=True,
                                                 text=True).stdout.strip()}}) + '\n')
print(json.dumps({{'type': 'thread.started', 'thread_id': 'th-123'}}), flush=True)
task = re.search(r'task #(\d+)', prompt)
def tandem(*a):
    subprocess.run([sys.executable, '-m', 'tandemboard.cli', *a], check=True, stdout=subprocess.DEVNULL)
if 'step for task' in prompt:
    tandem('review', task[1], 'changes', '-m', 'tests fail')
elif 'Job: implement' in prompt:
    tandem('move', task[1], 'next', '-m', 'done')
print(json.dumps({{'type': 'item.completed', 'item': {{'type': 'agent_message', 'text': 'all done'}}}}))
open(out, 'w').write('all done')
print(json.dumps({{'type': 'turn.completed', 'usage': {{'input_tokens': 10}}}}))
"""

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='the fake agent is a POSIX script')


def seed(board: Board) -> dict:
    epic = board.create_epic('Checkout', description='New checkout', project='shop')
    t = board.create_task('Show the discount', 'human', 'me', project='shop', description='Under the total')
    board.update_task(t['id'], 'agent', 'claude', epic_id=epic['id'], notes='see cart.ts', mr_url='https://x/pull/3')
    board.create_task('Order email', 'human', 'me', project='shop')
    board.update_task(2, 'human', 'me', epic_id=epic['id'])
    board.comment(t['id'], 'Please keep the old layout', 'human', 'me')
    board.move(t['id'], 'review', 'agent', 'claude', note='missing test', data={'verdict': 'changes'})
    return board.get_task(t['id'])


def test_brief_carries_what_the_board_knows(board: Board) -> None:
    t = seed(board)
    run = board.create_run('review', task_id=t['id'], project='shop', column_id='review')
    board.update_run(run['id'], status='done', result='Found a missing test')
    brief = task_brief(board, t['id'])
    for part in (
        'Show the discount',
        'Under the total',
        'see cart.ts',
        'https://x/pull/3',
        'SHO-E1: Checkout',
        'SHO-2 Order email',
        'keep the old layout',
        'review verdict: changes',
        'Found a missing test',
    ):
        assert part in brief, part


def test_board_digest_lists_active_work(board: Board) -> None:
    board.create_task('Fix cart', 'human', 'me', project='shop', status='in_progress')
    board.create_task('Pay', 'human', 'me', project='shop', status='todo', assignee='agent')
    digest = board_digest(board, 'shop')
    assert 'In progress: SHO-1 Fix cart' in digest and 'not started: SHO-2 Pay' in digest
    assert board_digest(board, 'nothing') == ''


def test_custom_step_needs_instructions_and_defaults_to_read() -> None:
    cols = [dict(c) for c in TEMPLATES['classic']]
    tests = {'id': 'tests', 'role': 'review', 'next': 'done', 'job': 'custom', 'on_changes': 'in_progress'}
    with pytest.raises(ValueError, match='instructions'):
        normalize_columns([*cols, tests])
    out = normalize_columns([*cols, {**tests, 'instructions': '/run-tests'}])
    step = next(c for c in out if c['id'] == 'tests')
    assert step['access'] == 'read' and step['on_changes'] == 'in_progress' and step['instructions'] == '/run-tests'
    assert all(c['instructions'] == '' for c in out if c['job'] != 'custom')


def test_codex_argv_and_result(tmp_path: Path) -> None:
    home = tmp_path / 'home'
    (home / 'runs').mkdir(parents=True)
    job = Job('review', 'do it', 'be nice', tmp_path, 'run-7', 'n', write=False, model='gpt-x', home=home)
    argv = Codex().argv(job)
    assert argv[1:4] == ['exec', '--json', '--skip-git-repo-check'] and argv[-1].startswith('be nice')
    assert ['-m', 'gpt-x'] == argv[argv.index('-m') : argv.index('-m') + 2]
    assert str(home) in argv and 'workspace-write' in argv
    log = home / 'runs' / '7.log'
    log.write_text(
        '\n'.join(
            json.dumps(e)
            for e in (
                {'type': 'thread.started', 'thread_id': 'abc'},
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok'}},
            )
        )
    )
    out = Codex().read(log, '')
    assert (out.result, out.is_error, out.session_id) == ('ok', False, 'abc')
    log.write_text(json.dumps({'type': 'turn.failed', 'error': {'message': 'token expired'}}))
    out = Codex().read(log, '')
    assert out.is_error and out.result == 'token expired'
    assert agents.adapter('codex').resume('/r', 'abc') == 'cd /r && codex resume abc'


def stop_hook(monkeypatch: pytest.MonkeyPatch, run_id: int) -> dict | None:
    monkeypatch.setenv('TANDEM_RUN_ID', str(run_id))
    monkeypatch.setattr('sys.stdin', io.StringIO(''))
    return hooks.stop()


def test_stop_hook_blocks_until_the_agent_reports(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    t = board.create_task('a', 'human', 'me', status='ai_review')
    run = board.create_run('review', task_id=t['id'], column_id='ai_review')
    first = stop_hook(monkeypatch, run['id'])
    assert first and first['decision'] == 'block' and 'tandem review 1' in first['reason']
    assert stop_hook(monkeypatch, run['id'])  # second time still blocks
    assert stop_hook(monkeypatch, run['id']) is None  # then gives up: the runner handles it
    run2 = board.create_run('review', task_id=t['id'], column_id='ai_review')
    board.move(t['id'], 'human_review', 'agent', 'claude')
    assert stop_hook(monkeypatch, run2['id']) is None


@pytest.fixture
def codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / 'fake-codex'
    script.write_text(FAKE_CODEX.format(python=sys.executable))
    script.chmod(0o755)
    log = tmp_path / 'calls.jsonl'
    monkeypatch.setenv('TANDEM_CODEX_BIN', str(script))
    monkeypatch.setenv('FAKE_LOG', str(log))
    monkeypatch.setenv('PYTHONPATH', str(Path(__file__).parent.parent))
    return log


def git_repo(path: Path) -> Path:
    path.mkdir()
    for cmd in (
        ['init', '-q', '-b', 'main'],
        ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init'],
    ):
        subprocess.run(['git', *cmd], cwd=path, check=True)
    return path


def finish(runner: Runner, board: Board, run_id: int) -> dict:
    for _ in range(100):
        runner.tick()
        run = board.get_run(run_id)
        if run['status'] not in ('queued', 'running'):
            return run
        time.sleep(0.1)
    raise AssertionError('run did not finish')


def test_codex_custom_step_and_work_in_a_worktree(board: Board, tmp_path: Path, codex: Path) -> None:
    repo = git_repo(tmp_path / 'repo')
    board.link_dir(str(repo), 'shop')
    cols = [dict(c) for c in TEMPLATES['ai_review']]
    cols.insert(
        3,
        {
            'id': 'tests',
            'role': 'review',
            'next': 'ai_review',
            'job': 'custom',
            'on_changes': 'rework',
            'instructions': 'Run the tests',
        },
    )
    next(c for c in cols if c['id'] == 'in_progress').update(next='tests', job='work')
    board.update_settings({'columns': cols, 'features': {'agent_jobs': True}, 'agent': {'cli': 'codex'}})
    runner = Runner(board)
    runner.tick()

    t = board.create_task('a', 'human', 'me', project='shop', status='todo', assignee='agent')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = finish(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'done' and run['cli'] == 'codex' and run['session_id'] == 'th-123'
    call = json.loads(codex.read_text().splitlines()[0])
    assert call['branch'] == f'tandem/tandem-{t["id"]}-work-{run["id"]}' and 'worktrees' in call['cwd']
    assert call['author'] == 'codex-work'

    assert board.get_task(t['id'])['status'] == 'tests'  # the custom step starts next
    runner.tick()
    run = finish(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['kind'] == 'custom' and run['status'] == 'done'
    assert board.get_task(t['id'])['status'] == 'rework'
    assert 'codex resume th-123' in resume_command(run)


def test_claude_review_may_write_rules_and_read_with_shell(tmp_path: Path) -> None:
    job = Job('review', 'p', 's', tmp_path, 'sid', 'n', write=False, extra_tools=['Bash(npm test *)'])
    argv = agents.Claude().argv(job)
    tools = argv[argv.index('--allowedTools') + 1 :]
    assert argv[argv.index('--permission-mode') + 1] == 'dontAsk'
    assert 'Edit(./.tandem/**)' in tools and 'Bash(git grep *)' in tools and 'Bash(echo *)' in tools
    assert 'Bash(npm test *)' in tools and not any(t.startswith('Write(') for t in tools)
    custom = agents.Claude().argv(Job('custom', 'p', 's', tmp_path, 'sid', 'n', write=False))
    assert 'Edit(./.tandem/**)' not in custom and 'Edit' in custom[custom.index('--disallowedTools') + 1 :]
