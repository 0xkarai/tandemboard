import subprocess
from pathlib import Path

import pytest

from tandemboard.cli import main
from tandemboard.db import Board


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    main(list(argv))
    return capsys.readouterr().out


def git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(path)], check=True)
    return path


def test_no_project_outside_repo(capsys: pytest.CaptureFixture[str]) -> None:
    assert 'no project here' in run(capsys, 'project')
    run(capsys, 'add', 'loose task')
    assert Board().get_task(1)['project'] == ''


def test_git_repository_name_is_the_default(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(git_repo(tmp_path / 'webapp'))
    run(capsys, 'add', 'a')
    assert Board().get_task(1)['project'] == 'webapp'
    assert run(capsys, 'project').startswith('webapp\n')


def test_linked_directory_wins_over_git_and_covers_subdirs(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = git_repo(tmp_path / 'api')
    (repo / 'src' / 'deep').mkdir(parents=True)
    run(capsys, 'project', 'link', 'acme-api', str(repo))
    monkeypatch.chdir(repo / 'src' / 'deep')
    run(capsys, 'add', 'a')
    assert Board().get_task(1)['project'] == 'acme-api'
    assert 'linked directory' in run(capsys, 'project', 'show')


def test_worktree_resolves_to_the_linked_main_repo(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = git_repo(tmp_path / 'main')
    git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
    subprocess.run([*git, 'commit', '-q', '--allow-empty', '-m', 'init'], check=True)
    subprocess.run([*git, 'worktree', 'add', '-q', str(tmp_path / 'wt'), '-b', 'feature'], check=True)
    run(capsys, 'project', 'link', 'shop', str(repo))
    monkeypatch.chdir(tmp_path / 'wt')
    assert run(capsys, 'project').startswith('shop\n')


def test_env_overrides_everything(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('TANDEM_PROJECT', 'forced')
    assert run(capsys, 'project').startswith('forced\n')


def test_ls_is_scoped_to_the_current_project(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run(capsys, 'add', 'from webapp', '-p', 'webapp')
    run(capsys, 'add', 'from mobile', '-p', 'mobile')
    monkeypatch.setenv('TANDEM_PROJECT', 'webapp')
    out = run(capsys, 'ls')
    assert 'from webapp' in out and 'from mobile' not in out
    assert 'from mobile' in run(capsys, 'ls', '-p', 'all')
    assert 'from mobile' in run(capsys, 'ls', '-p', 'mobile')


def test_projects_overview_rename_and_unlink(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run(capsys, 'add', 'a', '-p', 'old', '-s', 'blocked')
    run(capsys, '--as', 'human', 'add', 'b', '-p', 'old', '-s', 'done')
    run(capsys, 'epic', 'add', 'Goal', '-p', 'old')
    run(capsys, 'project', 'link', 'old', str(tmp_path))
    overview = Board().projects_overview()
    old = next(p for p in overview if p['name'] == 'old')
    assert (old['total'], old['open'], old['counts']['blocked'], old['epics']) == (2, 1, 1, 1)
    assert old['dirs'] == [str(tmp_path.resolve())]
    assert 'tasks moved: 2' in run(capsys, 'project', 'rename', 'old', 'new')
    assert {p['name'] for p in Board().projects_overview()} == {'new'}
    assert 'unlinked' in run(capsys, 'project', 'unlink', str(tmp_path))
    assert Board().project_dirs() == []


def test_api_projects(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from tandemboard import server

    server.board = Board()
    server.board.create_task('a', 'human', 'me', project='webapp')
    server.board.create_task('b', 'human', 'me')
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    names = [p['name'] for p in client.get('/api/projects').json()]
    assert names == ['webapp', '']
    assert client.post('/api/projects/rename', json={'old': 'webapp', 'new': 'site'}).json() == {'moved': 1}
    assert 'site' in client.get('/api/meta').json()['projects']


def test_several_directories_one_project_with_components(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    back = git_repo(tmp_path / 'shop-api')
    front = git_repo(tmp_path / 'shop-web')
    run(capsys, 'project', 'link', 'shop', str(back), '-c', 'backend')
    run(capsys, 'project', 'link', 'shop', str(front), '-c', 'frontend')

    monkeypatch.chdir(back)
    assert run(capsys, 'project').startswith('shop / backend\n')
    run(capsys, 'add', 'Orders API returns totals', '-s', 'blocked')
    monkeypatch.chdir(front)
    run(capsys, 'add', 'Cart shows totals')
    run(capsys, 'add', 'Shared copy for both', '-c', '')

    board = Board()
    assert [(t['project'], t['component']) for t in (board.get_task(i) for i in (1, 2, 3))] == [
        ('shop', 'backend'),
        ('shop', 'frontend'),
        ('shop', ''),
    ]
    out = run(capsys, 'ls')  # the whole project from either directory
    assert '[shop/backend]' in out and '[shop/frontend]' in out and 'Shared copy' in out
    out = run(capsys, 'ls', '-c', 'backend')
    assert 'Orders API' in out and 'Cart' not in out

    shop = next(p for p in board.projects_overview() if p['name'] == 'shop')
    parts = {c['name']: (c['open'], c['counts']['blocked'], c['dirs']) for c in shop['components']}
    assert parts == {
        'backend': (1, 1, [str(back.resolve())]),
        'frontend': (1, 0, [str(front.resolve())]),
    }
    assert len(shop['dirs']) == 2

    run(capsys, 'edit', '2', '-c', 'none')
    assert board.get_task(2)['component'] == ''


def test_explicit_other_project_does_not_inherit_component(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run(capsys, 'project', 'link', 'shop', str(tmp_path / 'work'), '-c', 'backend')
    run(capsys, 'add', 'elsewhere', '-p', 'other')
    assert Board().get_task(1)['component'] == ''
