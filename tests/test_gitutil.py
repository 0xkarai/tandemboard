import subprocess
from pathlib import Path

import pytest

from tandemboard import gitutil, hooks
from tandemboard.db import Board


def repo_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / 'main'
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
    subprocess.run([*git, 'commit', '-q', '--allow-empty', '-m', 'init'], check=True)
    subprocess.run([*git, 'worktree', 'add', '-q', str(tmp_path / 'wt'), '-b', 'tandem/7-x'], check=True)
    return repo, tmp_path / 'wt'


def test_main_root_of_a_worktree_is_the_main_repository(tmp_path: Path) -> None:
    repo, wt = repo_with_worktree(tmp_path)
    assert gitutil.main_root(wt) == repo.resolve()
    assert gitutil.common_dir(wt) == (repo / '.git').resolve()
    assert gitutil.branch(wt) == 'tandem/7-x'
    assert gitutil.main_root(tmp_path) is None and gitutil.branch(tmp_path) == ''


def test_command_line_and_hooks_detect_the_same_project(
    board: Board, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, wt = repo_with_worktree(tmp_path)
    (wt / 'src').mkdir()
    monkeypatch.chdir(wt / 'src')
    assert gitutil.detect(board)['project'] == hooks.project_of(board, wt / 'src') == 'main'  # unlinked: the repo
    board.link_dir(str(repo), 'shop', 'api')
    found = gitutil.detect(board)
    assert (found['project'], found['component']) == ('shop', 'api')
    assert hooks.project_of(board, wt / 'src') == 'shop'
    assert hooks.task_of(wt) == 7
    monkeypatch.setenv('TANDEM_PROJECT', 'forced')
    assert gitutil.detect(board, tmp_path)['source'] == 'TANDEM_PROJECT'
    assert hooks.project_of(board, tmp_path) == 'forced'


def test_no_project_outside_git(board: Board, tmp_path: Path) -> None:
    assert gitutil.detect(board, tmp_path) == {'project': '', 'component': '', 'source': ''}
