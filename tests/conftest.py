from pathlib import Path

import pytest

from tandemboard.db import Board


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test gets its own board directory and a predictable environment."""
    home = tmp_path / 'home'
    work = tmp_path / 'work'
    work.mkdir()
    monkeypatch.chdir(work)  # outside any git repository
    monkeypatch.setenv('TANDEM_HOME', str(home))
    for var in ('TANDEM_LANG', 'TANDEM_AUTHOR', 'TANDEM_PROJECT', 'CLAUDECODE', 'AI_AGENT', 'CODEX_SANDBOX'):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('LANG', 'C.UTF-8')
    monkeypatch.delenv('LC_ALL', raising=False)
    monkeypatch.delenv('LC_MESSAGES', raising=False)
    return home


@pytest.fixture
def board(isolated_env: Path) -> Board:
    return Board()
