"""Starting a session step by step: settings, job, environment, the agent's own preparation; old worktrees."""

import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

from tandemboard import agents, worktrees
from tandemboard.agents import Claude, Codex, Job, LaunchError
from tandemboard.db import Board
from tandemboard.runner import (
    COPY_SUFFIX,
    KEEP_WORKTREES,
    Runner,
    build_env,
    build_job,
    check_limits,
    resolve_settings,
    run_name,
)
from tandemboard.workflow import TEMPLATES


@pytest.fixture
def fake_clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ('claude', 'codex'):  # any program that exists will do: nothing is started here
        monkeypatch.setenv(f'TANDEM_{name.upper()}_BIN', sys.executable)


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def repo_with_remote(tmp_path: Path) -> Path:
    remote = tmp_path / 'remote.git'
    git(tmp_path, 'init', '-q', '--bare', str(remote))
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
    git(repo, 'remote', 'add', 'origin', str(remote))
    git(repo, 'push', '-q', 'origin', 'main')
    return repo


def test_resolve_settings_overlays_the_project(board: Board, fake_clis: None, tmp_path: Path) -> None:
    board.update_settings({'agent': {'cli': 'claude', 'model': 'm-board', 'models': {'review': 'm-review'}}})
    board.update_project_settings('shop', {'cli': 'codex', 'sessions': 'terminal', 'allowed_tools': ['X']})
    settings = board.settings()
    run = {'kind': 'work'}
    plan = resolve_settings(run, settings, board.project_settings('shop'), tmp_path)
    # the board's models are Claude's: a Codex project skips them and runs its agent's default model
    assert (plan.cli, plan.model, plan.sessions, plan.allowed_tools) == ('codex', '', 'terminal', ['X'])
    assert plan.command == [sys.executable] and plan.cwd == tmp_path
    board.update_project_settings('shop', {'model': 'm-project'})
    assert resolve_settings({'kind': 'review'}, settings, board.project_settings('shop'), None).model == 'm-project'
    board.update_project_settings('shop', {'cli': ''})
    assert resolve_settings({'kind': 'review'}, settings, board.project_settings('shop'), None).model == 'm-review'


def test_resolve_settings_needs_the_cli(board: Board, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv('TANDEM_CLAUDE_BIN', str(tmp_path / 'missing'))
    with pytest.raises(LaunchError, match='not installed'):
        resolve_settings({'kind': 'work'}, board.settings(), board.project_settings('shop'), tmp_path)


def test_build_job_per_cli(board: Board, fake_clis: None, tmp_path: Path) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review'], 'agent': {'max_turns': 7}})
    t = board.create_task('a', 'human', 'me', project='shop', status='in_progress')
    work = board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
    review = board.create_run('review', task_id=t['id'], project='shop', column_id='ai_review')
    plan = resolve_settings(work, board.settings(), board.project_settings('shop'), tmp_path)

    job = build_job(board, work, plan)
    uuid.UUID(job.session_id)  # Claude Code gets its session id from the board
    assert job.write and job.worktree == run_name(work) and job.cwd == tmp_path and job.max_turns == 7
    assert job.log == board.root / 'runs' / f'{work["id"]}.log' and 'Job: implement' in job.prompt
    assert '--max-turns' in Claude().argv(job) and '--max-turns' not in Claude().argv(job, interactive=True)

    job = build_job(board, review, plan)
    assert not job.write and job.worktree == ''  # a reviewer reads the human's checkout

    plan.cli = 'codex'
    assert build_job(board, work, plan).session_id == ''  # Codex picks its own thread id

    plan.cwd = None
    with pytest.raises(LaunchError, match='No directory is linked'):
        build_job(board, work, plan)


def test_build_env(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('CLAUDECODE', '1')
    run = {'id': 5, 'kind': 'review', 'project': 'shop', 'component': 'api'}
    env = build_env(board.root, run, 'codex')
    assert env['TANDEM_RUN_ID'] == '5' and env['TANDEM_AUTHOR'] == 'codex-review' and env['TANDEM_COMPONENT'] == 'api'
    assert env['TANDEM_HOME'] == str(board.root) and 'CLAUDECODE' not in env


def test_prepare(tmp_path: Path) -> None:
    repo = repo_with_remote(tmp_path)
    home = tmp_path / 'home'
    job = Job('work', 'p', 's', repo, '', 'n', write=True, worktree='tandem-1-work-2', home=home)
    Codex().prepare(job)
    assert job.cwd == home / 'worktrees' / 'tandem-1-work-2' and git(job.cwd, 'branch', '--show-current') == (
        'tandem/tandem-1-work-2'
    )
    with pytest.raises(LaunchError, match='git worktree'):  # the branch exists already
        Codex().prepare(Job('work', 'p', 's', repo, '', 'n', write=True, worktree='tandem-1-work-2', home=home))

    claude = Job('work', 'p', 's', repo, 'sid', 'n', write=True, worktree='tandem-1-work-3', home=home)
    Claude().prepare(claude)  # Claude Code makes its own worktree; the board adds the stop hook
    assert claude.cwd == repo and agents.STOP_HOOK in str(claude.settings)
    assert Claude().workdir(str(repo), 'tandem-1-work-3') is None
    (repo / '.claude' / 'worktrees' / 'tandem-1-work-3').mkdir(parents=True)
    assert Claude().workdir(str(repo), 'tandem-1-work-3') == repo / '.claude' / 'worktrees' / 'tandem-1-work-3'
    assert Codex().workdir(str(repo), 'tandem-1-work-3') is None


def test_codex_last_message_lives_next_to_the_log(tmp_path: Path) -> None:
    log = tmp_path / 'runs' / '9.log'
    log.parent.mkdir()
    job = Job('review', 'p', 's', tmp_path, '', 'n', write=False, log=log)
    argv = Codex().argv(job)
    assert argv[argv.index('-o') + 1] == str(tmp_path / 'runs' / '9.last.txt')
    log.write_text('{"type": "thread.started", "thread_id": "th"}\n')
    (tmp_path / 'runs' / '9.last.txt').write_text('final words')
    assert Codex().read(log, '').result == 'final words' and Codex().session_id_from_log(log) == 'th'


def test_old_clean_worktrees_are_removed(board: Board, tmp_path: Path) -> None:
    repo = repo_with_remote(tmp_path)
    t = board.create_task('a', 'human', 'me', project='shop')
    old = '2000-01-01T00:00:00+00:00'

    def session(state: str, finished: str | None, push: bool = True, dirty: bool = False) -> tuple[dict, Path]:
        run = board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
        path = worktrees.make(repo, board.root, run_name(run), branch=True)
        git(path, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', run_name(run))
        if push:
            git(path, 'push', '-q', 'origin', 'HEAD')
        if dirty:
            (path / 'new.txt').write_text('x')
        fields = {'status': state, 'cwd': str(path), 'cli': 'codex', 'session_id': 'th'}
        return board.update_run(run['id'], **fields, **({'finished_at': finished} if finished else {})), path

    done, done_path = session('done', old)
    _, failed_path = session('failed', old)
    recent, recent_path = session('done', None)  # finished just now: kept to be resumed
    board.update_run(recent['id'], finished_at=board.get_run(recent['id'])['created_at'])
    _, running_path = session('running', None)
    _, unpushed_path = session('done', old, push=False)
    _, dirty_path = session('done', old, dirty=True)
    stranger = board.root / 'worktrees' / 'not-a-run'
    stranger.mkdir()

    removed = Runner(board).sweep_worktrees()
    assert sorted(removed) == sorted([done_path, failed_path])
    assert not done_path.exists() and not failed_path.exists()
    for kept in (recent_path, running_path, unpushed_path, dirty_path, stranger):
        assert kept.is_dir()
    assert Path(board.get_run(done['id'])['cwd']).resolve() == repo.resolve()  # resumed from the repository now
    assert f'tandem/{run_name(done)}' in git(repo, 'branch', '--list')  # the branch stays
    assert KEEP_WORKTREES >= 24 * 3600


def test_the_runner_sweeps_once_in_a_while(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = Runner(board)
    calls: list[int] = []
    monkeypatch.setattr(runner, 'sweep_worktrees', lambda: calls.append(1) or [])
    runner.tick()
    runner.tick()
    assert calls == [1]


def test_only_board_made_worktrees_are_removed(tmp_path: Path) -> None:
    repo = repo_with_remote(tmp_path)
    assert worktrees.remove_if_clean(repo, tmp_path / 'home' / 'worktrees') is None and repo.is_dir()


def test_old_claude_worktrees_are_removed_too(board: Board, tmp_path: Path) -> None:
    repo = repo_with_remote(tmp_path)
    board.link_dir(str(repo), 'shop')
    t = board.create_task('a', 'human', 'me', project='shop')
    old = '2000-01-01T00:00:00+00:00'
    own = repo / '.claude' / 'worktrees'

    def session(name: str = '', push: bool = True, cli: str = 'claude') -> tuple[dict, Path]:
        run = board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
        path = own / (name or run_name(run))
        git(repo, 'worktree', 'add', '-q', str(path), '-b', f'worktree-{path.name}')  # as `claude --worktree` does
        git(path, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', path.name)
        if push:
            git(path, 'push', '-q', 'origin', 'HEAD')
        fields = {'status': 'done', 'cwd': str(path), 'cli': cli, 'session_id': 'sid', 'finished_at': old}
        return board.update_run(run['id'], **fields), path

    done, done_path = session()
    _, unpushed_path = session(push=False)
    _, human_path = session(name='my-feature-1')  # not named after a run: the human's own
    _, codex_path = session(cli='codex')  # Claude Code's folder only holds Claude Code sessions

    assert Runner(board).sweep_worktrees() == [done_path]
    assert not done_path.exists()
    for kept in (unpushed_path, human_path, codex_path):
        assert kept.is_dir()
    assert Path(board.get_run(done['id'])['cwd']).resolve() == repo.resolve()  # resumed from the repository now
    assert f'worktree-{run_name(done)}' in git(repo, 'branch', '--list')  # the branch stays


def test_the_sweep_does_not_hold_the_runner_lock(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = Runner(board)
    free: list[bool] = []

    def try_lock() -> None:  # what Stop or cancel from the board does, in another thread
        got = runner._lock.acquire(timeout=1)
        free.append(got)
        if got:
            runner._lock.release()

    def sweep() -> list[Path]:
        other = threading.Thread(target=try_lock)
        other.start()
        other.join()
        return []

    monkeypatch.setattr(runner, 'sweep_worktrees', sweep)
    runner.tick()
    assert free == [True]


def test_a_read_only_codex_session_gets_a_throwaway_copy(board: Board, fake_clis: None, tmp_path: Path) -> None:
    repo = repo_with_remote(tmp_path)
    (repo / '.tandem').mkdir()
    (repo / '.tandem' / 'review.md').write_text('rules')
    board.update_settings({'columns': TEMPLATES['ai_review']})
    t = board.create_task('a', 'human', 'me', project='shop', status='ai_review')
    review = board.create_run('review', task_id=t['id'], project='shop', column_id='ai_review')
    plan = resolve_settings(review, board.settings(), board.project_settings('shop'), repo)
    job = build_job(board, review, plan, read_only=True)
    assert job.copy == run_name(review) + COPY_SUFFIX and job.worktree == ''

    Claude().prepare(job)  # Claude Code keeps a reviewer out by its deny rules: it reads the checkout
    assert job.cwd == repo
    Codex().prepare(job)
    assert job.cwd == board.root / 'worktrees' / job.copy
    assert (job.cwd / '.tandem' / 'review.md').read_text() == 'rules'
    assert not git(job.cwd, 'branch', '--show-current')  # detached: nothing to push from

    (tmp_path / 'nogit').mkdir()
    prioritize = Job('prioritize', 'p', 's', tmp_path / 'nogit', '', 'n', write=False, copy='x-copy', home=board.root)
    Codex().prepare(prioritize)  # not a git repository: order the tasks without the code at hand
    assert prioritize.cwd == board.root


def test_limits_and_the_reviewer_token(board: Board, fake_clis: None, monkeypatch: pytest.MonkeyPatch) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    t = board.create_task('a', 'human', 'me', project='shop', status='ai_review')
    review = board.create_run('review', task_id=t['id'], project='shop', column_id='ai_review')
    work = board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
    plan = resolve_settings(review, board.settings(), board.project_settings('shop'), None)
    monkeypatch.delenv('TANDEM_REVIEW_GH_TOKEN', raising=False)
    monkeypatch.delenv('TANDEM_REVIEW_GITLAB_TOKEN', raising=False)
    assert check_limits(board, review, plan) is True and check_limits(board, work, plan) is False
    plan.cli = 'codex'  # Codex cannot filter commands: a reviewer with the human's login waits for a decision
    with pytest.raises(LaunchError, match='Not started'):
        check_limits(board, review, plan)

    monkeypatch.setenv('TANDEM_REVIEW_GH_TOKEN', 'comment-only')
    assert check_limits(board, review, plan) is True
    assert build_env(board.root, review, 'codex', read_only=True)['GH_TOKEN'] == 'comment-only'
    env = build_env(board.root, work, 'codex')
    assert 'TANDEM_REVIEW_GH_TOKEN' not in env and env.get('GH_TOKEN') != 'comment-only'


def test_the_sweep_leaves_read_only_copies_alone(board: Board, tmp_path: Path) -> None:
    repo = repo_with_remote(tmp_path)
    board.link_dir(str(repo), 'shop')
    run = board.create_run('review', project='shop', cli='codex')
    copy = worktrees.make(repo, board.root, run_name(run) + COPY_SUFFIX, branch=False)
    board.update_run(run['id'], status='done', cwd=str(copy), finished_at='2000-01-01T00:00:00+00:00')
    assert Runner(board).sweep_worktrees() == [] and copy.is_dir()  # drop_copy() owns those, not the week-old sweep
