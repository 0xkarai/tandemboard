from pathlib import Path
from typing import Any

import pytest

from tandemboard.db import Board
from tandemboard.runner import Runner


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test gets its own board directory and a predictable environment."""
    home = tmp_path / 'home'
    work = tmp_path / 'work'
    work.mkdir()
    monkeypatch.chdir(work)  # outside any git repository
    monkeypatch.setenv('TANDEM_HOME', str(home))
    for var in (
        'TANDEM_LANG',
        'TANDEM_AUTHOR',
        'TANDEM_PROJECT',
        'TANDEM_COMPONENT',
        'TANDEM_RUN_ID',
        'TANDEM_TERMINAL',
        'TERM_PROGRAM',
        'CLAUDECODE',
        'AI_AGENT',
        'CODEX_SANDBOX',
        'TANDEM_REVIEW_GH_TOKEN',
        'TANDEM_REVIEW_GITLAB_TOKEN',
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('LANG', 'C.UTF-8')
    monkeypatch.delenv('LC_ALL', raising=False)
    monkeypatch.delenv('LC_MESSAGES', raising=False)
    return home


@pytest.fixture
def board(isolated_env: Path) -> Board:
    return Board()


def finish_run(runner: Runner, board: Board, run_id: int, timeout: float = 30) -> dict[str, Any]:
    """Drives the runner until the run ends: waits on the agent process instead of polling with sleeps."""
    for _ in range(20):
        runner.tick()  # launches queued runs, reaps finished ones
        run = board.get_run(run_id)
        if run['status'] not in ('queued', 'running'):
            return run
        proc = runner.procs.get(run_id)
        if proc is not None:
            proc.wait(timeout=timeout)
    raise AssertionError(f'run {run_id} did not finish: {board.get_run(run_id)["status"]}')
