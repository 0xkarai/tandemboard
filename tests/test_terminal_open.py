import os
import subprocess
import sys
import time
from typing import Any

import pytest

from tandemboard import terminal
from tandemboard.terminal import Launch


def launching(monkeypatch: pytest.MonkeyPatch, launch: Launch | None) -> None:
    monkeypatch.setattr(terminal, 'launch_for', lambda command, setting='auto': launch)


def python(code: str) -> list[str]:
    return [sys.executable, '-c', code]


def test_a_launcher_that_fails_at_once_is_reported_at_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # a terminal program that cannot start (a wrong flag, no display): not two minutes of waiting for the window
    launching(monkeypatch, Launch(python('import sys; sys.stderr.write("cannot open display\\n"); sys.exit(3)')))
    assert terminal.open_window('tandem run 7 --attach') is False
    assert 'Could not open a terminal window: cannot open display' in capsys.readouterr().err


def test_a_silent_failure_names_the_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launching(monkeypatch, Launch(python('raise SystemExit(4)'), quick=True))
    assert terminal.open_window('tandem run 7 --attach') is False
    assert 'exit code 4' in capsys.readouterr().err


def test_a_terminal_that_keeps_running_is_opened_after_a_short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    launching(monkeypatch, Launch(python('import time; time.sleep(3)')))
    begun = time.monotonic()
    assert terminal.open_window('tandem run 7 --attach') is True
    assert time.monotonic() - begun < terminal.START_WAIT + 1.5  # not until the terminal exits


def test_a_launcher_that_hands_the_window_over_and_exits_is_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    launching(monkeypatch, Launch(python('pass'), quick=True))
    assert terminal.open_window('tandem run 7 --attach') is True


def test_a_missing_launcher_is_not_opened(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    launching(monkeypatch, Launch(['/no/such/terminal-program']))
    assert terminal.open_window('tandem run 7 --attach') is False
    assert 'Could not open a terminal window' in capsys.readouterr().err
    launching(monkeypatch, None)
    assert terminal.open_window('tandem run 7 --attach') is False


def test_prepare_runs_before_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []
    launching(monkeypatch, Launch(python('pass'), quick=True, prepare=lambda: done.append('written')))
    assert terminal.open_window('tandem run 7 --attach') is True and done == ['written']


def test_osascript_wait_is_short_enough_not_to_stall_the_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    launching(monkeypatch, Launch(['osascript', '-e', 'x'], quick=True))
    waits: list[float] = []

    class Asking:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def wait(self, timeout: float) -> int:
            waits.append(timeout)
            raise subprocess.TimeoutExpired('osascript', timeout)

    monkeypatch.setattr(subprocess, 'Popen', Asking)
    assert terminal.open_window('tandem run 7 --follow') is True  # macOS still asking: treated as opened
    assert waits and waits[0] <= 10


@pytest.mark.skipif(os.name == 'nt', reason='POSIX shell')
def test_a_command_with_cmd_whose_terminal_is_missing_fails_at_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, 'platform', 'linux')
    assert terminal.open_window('tandem run 7 --attach', 'no-such-terminal-xyz -e {cmd}') is False
    assert 'no-such-terminal-xyz' in capsys.readouterr().err
