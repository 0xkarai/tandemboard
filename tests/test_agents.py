import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import finish_run

from tandemboard import agents, hooks, worktrees
from tandemboard.agents import Codex, Job
from tandemboard.context import board_digest, task_brief
from tandemboard.db import Board
from tandemboard.proc import start_time
from tandemboard.runner import COPY_SUFFIX, Runner, resume_command
from tandemboard.workflow import TEMPLATES, normalize_columns

FAKE_CODEX = r"""#!{python}
import json, os, re, subprocess, sys
args = sys.argv[1:]
prompt = args[-1]
out = args[args.index('-o') + 1]
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps({{'args': args[:-1], 'cwd': os.getcwd(), 'author': os.environ['TANDEM_AUTHOR'],
                        'branch': subprocess.run(['git', 'branch', '--show-current'], capture_output=True,
                                                 text=True).stdout.strip(),
                        'gh': os.environ.get('GH_TOKEN', ''), 'rules': os.path.isfile('.tandem/work.md')}}) + '\n')
print(json.dumps({{'type': 'thread.started', 'thread_id': 'th-123'}}), flush=True)
task = re.search(r'task #(\d+)', prompt)
def tandem(*a):
    subprocess.run([sys.executable, '-m', 'tandemboard.cli', *a], check=True, stdout=subprocess.DEVNULL)
if 'step for task' in prompt:
    os.makedirs('.tandem', exist_ok=True)
    open('.tandem/checks.md', 'w').write('run the tests')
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
    tests = {'id': 'tests', 'role': 'review', 'next': 'review', 'job': 'custom', 'on_changes': 'in_progress'}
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


def test_codex_custom_step_and_work_in_a_worktree(
    board: Board, tmp_path: Path, codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('TANDEM_REVIEW_GH_TOKEN', 'comment-only')
    monkeypatch.setenv('GH_TOKEN', 'human-login')
    repo = git_repo(tmp_path / 'repo')
    (repo / '.tandem').mkdir()
    (repo / '.tandem' / 'work.md').write_text('rules not committed')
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
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['status'] == 'done' and run['cli'] == 'codex' and run['session_id'] == 'th-123'
    call = json.loads(codex.read_text().splitlines()[0])
    assert call['branch'] == f'tandem/tandem-{t["id"]}-work-{run["id"]}' and 'worktrees' in call['cwd']
    assert call['author'] == 'codex-work' and call['rules']  # the untracked rules came along
    assert call['gh'] == 'human-login'  # a session that pushes keeps the human's login

    assert board.get_task(t['id'])['status'] == 'tests'  # the custom step starts next
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['kind'] == 'custom' and run['status'] == 'done'
    assert board.get_task(t['id'])['status'] == 'rework'
    assert 'codex resume th-123' in resume_command(run)
    # a step that only checks works in a throwaway copy with the reviewer token, the copy is gone afterwards
    call = json.loads(codex.read_text().splitlines()[1])
    assert call['cwd'].endswith('-copy') and call['branch'] == '' and call['gh'] == 'comment-only'
    assert not Path(call['cwd']).exists() and run['cwd'] == str(repo)
    assert (repo / '.tandem' / 'checks.md').read_text() == 'run the tests'  # rules it wrote reach the project
    assert '.git' not in ' '.join(call['args'])  # the repository is not writable: it cannot commit


def test_a_task_runs_in_the_agent_it_names(board: Board, tmp_path: Path, codex: Path) -> None:
    board.link_dir(str(git_repo(tmp_path / 'repo')), 'shop')
    cols = [dict(c) for c in TEMPLATES['ai_review']]
    next(c for c in cols if c['id'] == 'in_progress').update(job='work')
    agent = {'cli': 'claude', 'model': 'sonnet', 'models': {'work': 'haiku'}}
    board.update_settings({'columns': cols, 'features': {'agent_jobs': True}, 'agent': agent})
    board.update_project_settings('shop', {'cli': 'claude', 'model': 'opus'})
    runner = Runner(board)
    runner.tick()
    t = board.create_task('a', 'human', 'me', project='shop', status='todo', assignee='agent', cli='codex')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['cli'] == 'codex'  # the task's choice wins over the project's and the board's agent
    call = json.loads(codex.read_text().splitlines()[0])
    assert call['author'] == 'codex-work'
    assert '-m' not in call['args']  # the Claude models of the board and the project are not passed to Codex


FAKE_KIMI = r"""#!{python}
import json, os, re, subprocess, sys
args = sys.argv[1:]
prompt = args[args.index('-p') + 1]
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps({{'args': args, 'cwd': os.getcwd(), 'author': os.environ['TANDEM_AUTHOR']}}) + '\n')
task = re.search(r'task #(\d+)', prompt)
call = {{'type': 'function', 'id': 't1', 'function': {{'name': 'Shell', 'arguments': '{{"command": "tandem move"}}'}}}}
print(json.dumps({{'role': 'assistant', 'tool_calls': [call]}}), flush=True)
if 'Job: implement' in prompt:
    subprocess.run([sys.executable, '-m', 'tandemboard.cli', 'move', task[1], 'next', '-m', 'done'], check=True,
                   stdout=subprocess.DEVNULL)
print(json.dumps({{'role': 'tool', 'tool_call_id': 't1', 'content': 'ok'}}))
print(json.dumps({{'role': 'assistant', 'content': 'kimi done'}}))
print(json.dumps({{'role': 'meta', 'type': 'session.resume_hint', 'session_id': 'ses-9', 'command': 'kimi -r ses-9'}}))
"""


@pytest.fixture
def kimi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / 'fake-kimi'
    script.write_text(FAKE_KIMI.format(python=sys.executable))
    script.chmod(0o755)
    log = tmp_path / 'kimi-calls.jsonl'
    monkeypatch.setenv('TANDEM_KIMI_BIN', str(script))
    monkeypatch.setenv('FAKE_LOG', str(log))
    monkeypatch.setenv('PYTHONPATH', str(Path(__file__).parent.parent))
    return log


def work_board(board: Board, tmp_path: Path, **work: str) -> Runner:
    board.link_dir(str(git_repo(tmp_path / 'repo')), 'shop')
    cols = [dict(c) for c in TEMPLATES['ai_review']]
    next(c for c in cols if c['id'] == 'in_progress').update(job='work', **work)
    board.update_settings({'columns': cols, 'features': {'agent_jobs': True}, 'agent': {'cli': 'claude'}})
    runner = Runner(board)
    runner.tick()
    return runner


def test_a_column_runs_its_job_in_the_agent_it_names(board: Board, tmp_path: Path, codex: Path) -> None:
    runner = work_board(board, tmp_path, agent='codex')
    t = board.create_task('a', 'human', 'me', project='shop', status='todo', assignee='agent')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert run['cli'] == 'codex'  # the column's agent wins over the board's
    assert json.loads(codex.read_text().splitlines()[0])['author'] == 'codex-work'


def test_a_task_agent_wins_over_the_column_agent(board: Board, tmp_path: Path, kimi: Path) -> None:
    runner = work_board(board, tmp_path, agent='codex')
    t = board.create_task('a', 'human', 'me', project='shop', status='todo', assignee='agent', cli='kimi')
    board.move(t['id'], 'in_progress', 'human', 'me')
    runner.tick()
    run = finish_run(runner, board, board.list_runs(task_id=t['id'])[0]['id'])
    assert (run['cli'], run['status'], run['result'], run['session_id']) == ('kimi', 'done', 'kimi done', 'ses-9')
    call = json.loads(kimi.read_text().splitlines()[0])
    assert call['author'] == 'kimi-work' and '--output-format' in call['args']
    assert Path(call['cwd']).parent == board.root / worktrees.FOLDER  # a worktree from the board, not the checkout
    assert board.get_task(t['id'])['status'] == 'ai_review'
    assert resume_command(run) == f'cd {run["cwd"]} && {os.environ["TANDEM_KIMI_BIN"]} -S ses-9'


def test_kimi_argv_and_failed_result(tmp_path: Path) -> None:
    job = Job('work', 'do it', 'be nice', tmp_path, '', 'n', write=True, model='k2', home=tmp_path / 'home')
    argv = agents.adapter('kimi').argv(job)
    assert argv[1] == '-p' and argv[2].startswith('be nice') and argv[2].endswith('do it')
    assert ['-m', 'k2'] == argv[argv.index('-m') : argv.index('-m') + 2] and str(tmp_path / 'home') in argv
    assert '--output-format' not in agents.adapter('kimi').argv(job, interactive=True)
    log = tmp_path / 'k.log'
    log.write_text(json.dumps({'type': 'error', 'code': 'X', 'message': 'session busy'}) + '\nTraceback\n')
    out = agents.adapter('kimi').read(log, '')
    assert out.is_error and out.result == 'session busy'


def test_kimi_log_reads_well() -> None:
    from tandemboard.live import pretty

    call = {'type': 'function', 'id': '1', 'function': {'name': 'Shell', 'arguments': '{"command": "git status"}'}}
    lines = [
        {'role': 'assistant', 'content': 'Looking', 'tool_calls': [call]},
        {'role': 'tool', 'tool_call_id': '1', 'content': 'clean'},
        {'role': 'meta', 'type': 'session.resume_hint', 'session_id': 's', 'command': 'kimi -r s'},
    ]
    assert pretty('kimi', '\n'.join(json.dumps(x) for x in lines)) == 'Looking\n$ git status\n── finished ──'


def test_column_agent_is_validated_and_dropped_without_a_job() -> None:
    cols = [dict(c) for c in TEMPLATES['classic']]
    with pytest.raises(ValueError, match='agent must be one of'):
        normalize_columns([{**c, 'agent': 'gpt', 'job': 'work'} if c['id'] == 'in_progress' else c for c in cols])
    out = normalize_columns([{**c, 'agent': 'codex'} if c['id'] == 'todo' else c for c in cols])
    assert all(c['agent'] == '' for c in out)  # no job in that column: nothing to run


def test_codex_reviewer_waits_for_the_humans_decision(
    board: Board, tmp_path: Path, codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv('TANDEM_REVIEW_GH_TOKEN', raising=False)
    monkeypatch.delenv('TANDEM_REVIEW_GITLAB_TOKEN', raising=False)
    board.link_dir(str(git_repo(tmp_path / 'repo')), 'shop')
    settings = {'columns': TEMPLATES['ai_review'], 'features': {'agent_jobs': True}, 'agent': {'cli': 'codex'}}
    board.update_settings(settings)
    runner = Runner(board)
    runner.tick()
    t = board.create_task('a', 'human', 'me', project='shop', status='in_progress')
    board.update_task(t['id'], 'human', 'me', mr_url='https://x/pull/1')
    board.move(t['id'], 'ai_review', 'human', 'me')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['status'] == 'failed' and 'Codex cannot limit' in run['result'] and not codex.exists()
    task = board.get_task(t['id'])
    assert task['status'] == 'blocked' and task['assignee'] == 'human'

    board.update_settings({'agent': {'accepted_gaps': ['codex_forge', 'unknown']}})
    assert board.settings()['agent']['accepted_gaps'] == ['codex_forge']
    board.move(t['id'], 'ai_review', 'human', 'me')
    runner.tick()
    run = board.list_runs(task_id=t['id'])[0]
    assert run['status'] == 'running' and run['cwd'].endswith('-copy')
    assert finish_run(runner, board, run['id'])['cwd'] == str(tmp_path / 'repo')


def test_runner_removes_a_copy_left_by_a_closed_terminal_window(board: Board, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / 'repo')
    board.link_dir(str(repo), 'shop')
    copy = worktrees.make(repo, board.root, 'tandem-1-review-1' + COPY_SUFFIX, branch=False)
    (copy / '.tandem').mkdir()
    (copy / '.tandem' / 'review.md').write_text('rules')
    run = board.create_run('review', project='shop', mode='terminal', cli='codex')
    # the agent reported, then the window closed and killed `tandem run --attach` before it removed the copy
    board.update_run(run['id'], status='done', cwd=str(copy), pid=os.getpid(), pid_started='not this process')
    runner = Runner(board)
    runner.tick()
    assert not copy.exists() and copy.name not in git_out(repo, 'worktree', 'list')
    assert (repo / '.tandem' / 'review.md').read_text() == 'rules' and board.get_run(run['id'])['cwd'] == str(repo)


def test_runner_keeps_the_copy_while_the_window_is_open(board: Board, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / 'repo')
    board.link_dir(str(repo), 'shop')
    copy = worktrees.make(repo, board.root, 'tandem-1-review-1' + COPY_SUFFIX, branch=False)
    run = board.create_run('review', project='shop', mode='terminal', cli='codex')
    board.update_run(run['id'], status='done', cwd=str(copy), pid=os.getpid(), pid_started=start_time(os.getpid()))
    Runner(board).tick()  # `tandem run --attach` still runs in its window and removes the copy itself
    assert copy.is_dir() and board.get_run(run['id'])['cwd'] == str(copy)


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(['git', *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def test_claude_review_may_write_rules_and_read_with_shell(tmp_path: Path) -> None:
    job = Job('review', 'p', 's', tmp_path, 'sid', 'n', write=False, extra_tools=['Bash(npm test *)'])
    argv = agents.Claude().argv(job)
    tools = argv[argv.index('--allowedTools') + 1 :]
    assert argv[argv.index('--permission-mode') + 1] == 'dontAsk'
    assert 'Edit(./.tandem/**)' in tools and 'Bash(git grep *)' in tools and 'Bash(echo *)' in tools
    assert 'Bash(npm test *)' in tools and not any(t.startswith('Write(') for t in tools)
    custom = agents.Claude().argv(Job('custom', 'p', 's', tmp_path, 'sid', 'n', write=False))
    assert 'Edit(./.tandem/**)' not in custom and 'Edit' in custom[custom.index('--disallowedTools') + 1 :]


def test_custom_command_starts_and_resumes_the_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('TANDEM_CLAUDE_BIN', raising=False)
    monkeypatch.delenv('TANDEM_CODEX_BIN', raising=False)
    assert agents.command('claude') == ['claude']
    assert agents.command('claude', '~/.claude/local/claude') == [str(Path.home() / '.claude/local/claude')]
    assert agents.command('codex', 'npx @openai/codex') == ['npx', '@openai/codex']
    assert agents.command('claude', '"unbalanced') == ['claude']
    job = Job('review', 'do it', 'sys', tmp_path, 's1', 'n', write=False, command=['npx', '@openai/codex'])
    assert Codex().argv(job)[:3] == ['npx', '@openai/codex', 'exec']
    claude = agents.Claude()
    assert claude.argv(Job('review', 'p', 's', tmp_path, 's1', 'n', write=False, command=['cc']))[:3] == [
        'cc',
        '-p',
        'p',
    ]
    assert claude.resume('/r', 'abc', '"/opt/my claude/claude"') == "cd /r && '/opt/my claude/claude' --resume abc"
    run = {'cli': 'codex', 'cwd': '/r', 'session_id': 'th-1'}
    assert resume_command(run, {'codex': 'npx @openai/codex'}) == 'cd /r && npx @openai/codex resume th-1'
    monkeypatch.setenv('TANDEM_CLAUDE_BIN', '/env/claude')  # the variable still wins (tests, development)
    assert agents.command('claude', 'cc') == ['/env/claude']


def test_installed_follows_the_custom_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('TANDEM_CLAUDE_BIN', raising=False)
    monkeypatch.delenv('TANDEM_CODEX_BIN', raising=False)
    monkeypatch.setenv('PATH', str(tmp_path / 'empty'))
    wrapper = tmp_path / 'claude-wrapper'
    wrapper.write_text('#!/bin/sh\n')
    wrapper.chmod(0o755)
    assert agents.installed() == []
    assert agents.installed({'claude': str(wrapper)}) == ['claude']


def test_commands_setting_is_validated(board: Board) -> None:
    s = board.update_settings({'agent': {'commands': {'claude': '  ~/bin/claude  ', 'other': 'x'}}})
    assert s['agent']['commands'] == {'claude': '~/bin/claude', 'codex': '', 'kimi': ''}
    with pytest.raises(ValueError, match='quotes'):
        board.update_settings({'agent': {'commands': {'codex': '"npx codex'}}})
