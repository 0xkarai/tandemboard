import subprocess
import sys
from pathlib import Path

import pytest

from tandemboard import terminal
from tandemboard.terminal import windows

HOME = 'C:\\Users\\John Smith\\.tandem'  # a space in the user folder is common on Windows
CMD = f'set "TANDEM_HOME={HOME}" && "C:\\Users\\John Smith\\.local\\bin\\tandem.exe" run 7 --attach'


@pytest.fixture(autouse=True)
def on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.delenv('TANDEM_TERMINAL', raising=False)
    monkeypatch.setattr(windows.tempfile, 'gettempdir', lambda: str(tmp_path / 'Temp Dir'))
    (tmp_path / 'Temp Dir').mkdir()


def split_like_crt(line: str) -> list[str]:
    """How a program (`wt`, `alacritty`, cmd's own `start`) splits its command line: the C runtime rules."""
    args: list[str] = []
    arg, quoted, slashes, started = '', False, 0, False
    for ch in line:
        if ch == '\\':
            slashes += 1
            continue
        if ch == '"':
            arg += '\\' * (slashes // 2)
            if slashes % 2:
                arg += '"'
            else:
                quoted = not quoted
            slashes, started = 0, True
            continue
        arg += '\\' * slashes
        slashes = 0
        if ch in ' \t' and not quoted:
            if started:
                args.append(arg)
            arg, started = '', False
        else:
            arg, started = arg + ch, True
    arg += '\\' * slashes
    if started:
        args.append(arg)
    return args


def script_of(launch: terminal.Launch | None) -> str:
    assert launch is not None and launch.prepare is not None
    launch.prepare()
    return windows.script_for(CMD).read_bytes().decode('utf-8')


def test_tandem_command_uses_cmd_syntax(tmp_path: Path) -> None:
    cmd = terminal.follow_command(7, tmp_path)
    assert cmd.startswith(f'set "TANDEM_HOME={tmp_path}" && "') and cmd.endswith('run 7 --follow')


def test_the_command_goes_whole_into_a_script() -> None:
    launch = terminal.launch_for(CMD)
    assert launch is not None and not windows.script_for(CMD).exists()  # written when the window opens
    # `@` instead of `echo off`, which would hide the prompt; UTF-8 for a non-ASCII user folder
    assert script_of(launch) == f'@chcp 65001 >nul\r\n@{CMD}\r\n'
    assert windows.script_for(CMD) == windows.script_for(CMD) != windows.script_for(CMD + ' ')


def test_percent_signs_stay_literal_in_the_script() -> None:
    command = 'set "TANDEM_HOME=C:\\100%\\.tandem" && tandem run 7 --attach'
    windows.write_script(command)
    assert 'C:\\100%%\\.tandem' in windows.script_for(command).read_text(encoding='utf-8')


def test_a_new_console_window_by_default() -> None:
    launch = terminal.launch_for(CMD)
    assert launch is not None and launch.quick
    assert launch.argv == f'cmd /c start "Tandem" cmd /k "{windows.script_for(CMD)}"'
    assert terminal.detected_terminal() == 'system'


def test_command_with_cmd_reaches_the_terminal_as_one_argument() -> None:
    launch = terminal.launch_for(CMD, 'wt -w 0 nt {cmd}')
    assert launch is not None and isinstance(launch.argv, str) and not launch.quick
    assert split_like_crt(launch.argv) == [
        'cmd',
        '/c',
        'wt',
        '-w',
        '0',
        'nt',
        'cmd',
        '/k',
        str(windows.script_for(CMD)),
    ]
    assert f'@{CMD}' in script_of(launch)


def test_terminal_given_by_its_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Windows Terminal takes the command as it is; the others need their own flag, like on Linux
    folder = tmp_path / 'Program Files'
    folder.mkdir()
    for name, flags in (('alacritty.exe', ['-e']), ('WezTerm.exe', ['start', '--']), ('wt.exe', [])):
        program = folder / name
        program.write_text('')
        launch = terminal.launch_for(CMD, str(program))
        assert launch is not None and isinstance(launch.argv, str)
        # nothing is cut at a space: the program gets the path of the script as one argument
        assert split_like_crt(launch.argv) == [str(program), *flags, 'cmd', '/k', str(windows.script_for(CMD))]
        assert f'@{CMD}' in script_of(launch)
    assert terminal.launch_for(CMD, str(tmp_path / 'gone.exe')) is None
    assert 'Terminal not found' in capsys.readouterr().err


def test_the_splitter_follows_the_crt_rules() -> None:
    line = subprocess.list2cmdline(['a b', 'c"d', 'e\\', 'f\\"g', ''])
    assert split_like_crt(line) == ['a b', 'c"d', 'e\\', 'f\\"g', '']


@pytest.mark.skipif(sys.platform != 'win32', reason='runs cmd.exe')
def test_cmd_runs_the_script_with_a_space_and_percent_in_the_home(tmp_path: Path) -> None:
    home = tmp_path / 'John Smith 100%' / '.tandem'
    command = f'set "TANDEM_HOME={home}" && "{sys.executable}" -c "import os; print(os.environ[\'TANDEM_HOME\'])"'
    windows.write_script(command)
    out = subprocess.run(f'cmd /c "{windows.script_for(command)}"', capture_output=True, text=True, check=True)
    assert out.stdout.strip() == str(home)
