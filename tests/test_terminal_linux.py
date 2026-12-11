import os
import sys
from pathlib import Path

import pytest

from tandemboard import terminal
from tandemboard.terminal import linux

CMD = 'tandem run 7 --follow'
SHELL = f'{CMD}; exec $SHELL'

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='POSIX paths and shell')


@pytest.fixture(autouse=True)
def on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.delenv('TANDEM_TERMINAL', raising=False)
    monkeypatch.delenv('TERM_PROGRAM', raising=False)


def installed(monkeypatch: pytest.MonkeyPatch, *missing: str) -> None:
    monkeypatch.setattr(linux.shutil, 'which', lambda name: None if name in missing else f'/usr/bin/{name}')


def test_tandem_command_sets_the_board_home(tmp_path: Path) -> None:
    cmd = terminal.follow_command(7, tmp_path)
    assert cmd.startswith(f'TANDEM_HOME={tmp_path} ') and cmd.endswith('run 7 --follow')
    assert terminal.attach_command(7, tmp_path).endswith('run 7 --attach')


def test_the_first_installed_emulator_runs_the_command_and_keeps_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch, 'x-terminal-emulator')
    assert terminal.launch_for(CMD) == terminal.Launch(['gnome-terminal', '--', 'sh', '-c', SHELL])
    installed(monkeypatch, 'x-terminal-emulator', 'gnome-terminal', 'konsole')
    assert terminal.launch_for(CMD) == terminal.Launch(['kitty', 'sh', '-c', SHELL])


def test_no_emulator_is_reported(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(linux.shutil, 'which', lambda name: None)
    assert terminal.launch_for(CMD) is None
    assert 'No terminal emulator found' in capsys.readouterr().err


def test_ghostty_runs_the_command_and_keeps_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch)
    launch = terminal.launch_for(CMD, 'ghostty')
    assert launch == terminal.Launch(['ghostty', '-e', 'sh', '-c', SHELL])
    monkeypatch.setenv('TERM_PROGRAM', 'ghostty')  # auto: the board was started from Ghostty
    assert terminal.detected_terminal() == 'ghostty'
    assert terminal.launch_for(CMD) == launch
    monkeypatch.delenv('TERM_PROGRAM')
    assert terminal.detected_terminal() == 'system'
    assert terminal.launch_for(CMD).argv[0] == 'x-terminal-emulator'  # type: ignore[union-attr]


def test_ghostty_chosen_but_missing_says_so_and_falls_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    installed(monkeypatch, 'ghostty')
    launch = terminal.launch_for(CMD, 'ghostty')
    assert launch is not None and launch.argv[0] == 'x-terminal-emulator'
    assert 'Ghostty is not installed' in capsys.readouterr().err


def test_command_with_cmd_goes_through_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('TANDEM_TERMINAL', 'myterm -e {cmd}')
    assert terminal.launch_for('echo hi') == terminal.Launch(['/bin/sh', '-c', "myterm -e 'echo hi'"])


def test_terminal_given_by_the_path_to_its_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, args in (('alacritty', ['-e']), ('kitty', []), ('wezterm', ['start', '--'])):
        program = tmp_path / name
        program.write_text('')
        assert terminal.launch_for(CMD, str(program)) == terminal.Launch([str(program), *args, 'sh', '-c', SHELL])
    monkeypatch.setenv('HOME', str(tmp_path))
    assert terminal.launch_for(CMD, '~/kitty') == terminal.Launch([str(tmp_path / 'kitty'), 'sh', '-c', SHELL])
    monkeypatch.setenv('TANDEM_TERMINAL', str(tmp_path / 'alacritty'))  # auto: the variable may hold a path too
    assert terminal.launch_for(CMD).argv[0] == str(tmp_path / 'alacritty')  # type: ignore[union-attr]
    assert terminal.launch_for(CMD, str(tmp_path / 'gone')) is None
    assert 'Terminal not found' in capsys.readouterr().err
