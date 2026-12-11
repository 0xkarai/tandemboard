import sys
from pathlib import Path

import pytest

from tandemboard import terminal

CMD = 'set "TANDEM_HOME=C:\\Users\\me\\.tandem" && "C:\\Tools\\tandem.exe" run 7 --attach'
IN_CONSOLE = f'cmd /k "{CMD}"'  # cmd /k drops the outer quotes; the && stays inside them for the launching cmd


@pytest.fixture(autouse=True)
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.delenv('TANDEM_TERMINAL', raising=False)


def test_tandem_command_uses_cmd_syntax(tmp_path: Path) -> None:
    cmd = terminal.follow_command(7, tmp_path)
    assert cmd.startswith(f'set "TANDEM_HOME={tmp_path}" && "') and cmd.endswith('run 7 --follow')


def test_a_new_console_window_by_default() -> None:
    launch = terminal.launch_for(CMD)
    # a command line as it is: Python's list quoting (\") means nothing to cmd.exe
    assert launch == terminal.Launch(f'cmd /c start "Tandem" {IN_CONSOLE}', quick=True)
    assert terminal.detected_terminal() == 'system'


def test_command_with_cmd_gets_the_whole_command_in_one_console() -> None:
    launch = terminal.launch_for(CMD, 'wt -w 0 nt {cmd}')
    assert launch == terminal.Launch(f'cmd /c wt -w 0 nt {IN_CONSOLE}')


def test_terminal_given_by_its_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Windows Terminal takes the command as it is; the others need their own flag, like on Linux
    for name, args in (('alacritty.exe', '-e '), ('WezTerm.exe', 'start -- '), ('wt.exe', '')):
        program = tmp_path / name
        program.write_text('')
        assert terminal.launch_for(CMD, str(program)) == terminal.Launch(f'"{program}" {args}{IN_CONSOLE}')
    assert terminal.launch_for(CMD, str(tmp_path / 'gone.exe')) is None
    assert 'Terminal not found' in capsys.readouterr().err
