import os
import plistlib
import sys
from pathlib import Path

import pytest

from tandemboard import terminal
from tandemboard.terminal import macos

CMD = 'tandem run 7 --follow'
SHELL = f'{CMD}; exec $SHELL'


@pytest.fixture(autouse=True)
def on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.delenv('TANDEM_TERMINAL', raising=False)
    monkeypatch.delenv('TERM_PROGRAM', raising=False)


def test_applescript_strings_are_escaped() -> None:
    assert macos.applescript('say "a\\b"') == '"say \\"a\\\\b\\""'


def test_terminal_app_is_the_default() -> None:
    launch = terminal.launch_for(CMD)
    assert launch is not None and launch.quick and launch.argv[:2] == ['osascript', '-e']
    assert f'tell application "Terminal"\nactivate\ndo script "{CMD}"' in launch.argv[2]


def test_warp_opens_its_launch_configuration_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    launch = terminal.launch_for(CMD, 'warp')
    assert launch is not None and launch.quick and launch.argv[0] == 'open'
    name = launch.argv[1].removeprefix('warp://launch/')
    assert name.startswith('tandem-') and '/' not in name  # Warp rejects paths in the link
    config = tmp_path / '.warp' / 'launch_configurations' / f'{name}.yaml'
    assert not config.exists()  # choosing the terminal writes nothing; opening the window does
    assert launch.prepare is not None
    launch.prepare()
    text = config.read_text(encoding='utf-8')
    assert f'name: {name}\n' in text and f'exec: "{CMD}"' in text


def test_iterm_window_comes_forward_and_types_the_command() -> None:
    launch = terminal.launch_for(CMD, 'iterm')
    assert launch is not None and launch.argv[:2] == ['osascript', '-e']
    script = launch.argv[2]
    assert 'activate' in script and f'write text "{CMD}"' in script
    # always a window of our own: after a launch the current window may be a restored session running a program
    assert 'create window with default profile' in script and 'current window' not in script
    # a just-launched iTerm opens its startup/restored windows first; ours waits for them so it ends up on top
    assert 'application "iTerm" is running' in script and '(count of windows) > 0' in script


def test_ghostty_opens_a_new_window_that_types_the_command() -> None:
    launch = terminal.launch_for('tandem run 7 --follow "a b"', 'ghostty')
    assert launch is not None and launch.argv[:2] == ['osascript', '-e']
    script = launch.argv[2]
    assert 'tell application "Ghostty"' in script and 'activate' in script
    # typed into the human's shell (not run as the window's command), so the window stays open afterwards
    assert 'set initial input of cfg to "tandem run 7 --follow \\"a b\\"" & linefeed' in script
    assert 'new window with configuration cfg' in script


def test_the_terminal_the_board_runs_in_is_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    for program, name in (('ghostty', 'ghostty'), ('iTerm.app', 'iterm'), ('WarpTerminal', 'warp'), ('', 'terminal')):
        monkeypatch.setenv('TERM_PROGRAM', program)
        assert terminal.detected_terminal() == name
    monkeypatch.setenv('TERM_PROGRAM', 'ghostty')
    launch = terminal.launch_for(CMD)
    assert launch is not None and 'tell application "Ghostty"' in launch.argv[2]


@pytest.mark.skipif(os.name == 'nt', reason='POSIX shell syntax')
def test_command_with_cmd_goes_through_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('TANDEM_TERMINAL', 'myterm -e {cmd}')
    launch = terminal.launch_for('echo hi')
    assert launch is not None and not launch.quick
    assert launch.argv == ['/bin/sh', '-c', "myterm -e 'echo hi'"]


@pytest.mark.skipif(os.name == 'nt', reason='POSIX paths and shell')
def test_terminal_given_by_the_path_to_a_macos_app(tmp_path: Path) -> None:
    app = tmp_path / 'Alacritty.app'
    (app / 'Contents' / 'MacOS').mkdir(parents=True)
    (app / 'Contents' / 'MacOS' / 'alacritty').write_text('')
    (app / 'Contents' / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'alacritty'}))
    program = str(app / 'Contents' / 'MacOS' / 'alacritty')
    expected = terminal.Launch([program, '-e', 'sh', '-c', SHELL])
    assert terminal.launch_for(CMD, str(app)) == expected
    assert terminal.launch_for(CMD, program) == expected
    # the apps the board drives by name stay on AppleScript, wherever they are installed
    launch = terminal.launch_for(CMD, '/Users/me/Apps/iTerm.app')
    assert launch is not None and launch.argv[0] == 'osascript' and 'tell application "iTerm"' in launch.argv[2]
    launch = terminal.launch_for(CMD, '/Applications/Ghostty.app/Contents/MacOS/ghostty')
    assert launch is not None and 'tell application "Ghostty"' in launch.argv[2]


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlinks')
def test_link_into_a_macos_app_is_followed(tmp_path: Path) -> None:
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    # Homebrew's `/opt/homebrew/bin/ghostty` links into Ghostty.app: AppleScript, not `ghostty -e`
    ghostty = tmp_path / 'Ghostty.app' / 'Contents' / 'MacOS' / 'ghostty'
    ghostty.parent.mkdir(parents=True)
    ghostty.write_text('')
    (bin_dir / 'ghostty').symlink_to(ghostty)
    launch = terminal.launch_for(CMD, str(bin_dir / 'ghostty'))
    assert launch is not None and launch.argv[0] == 'osascript' and 'tell application "Ghostty"' in launch.argv[2]
    # a link into another app runs as it is
    kitty = tmp_path / 'kitty.app' / 'Contents' / 'MacOS' / 'kitty'
    kitty.parent.mkdir(parents=True)
    kitty.write_text('')
    (bin_dir / 'kitty').symlink_to(kitty)
    assert terminal.launch_for(CMD, str(bin_dir / 'kitty')) == terminal.Launch(
        [str(bin_dir / 'kitty'), 'sh', '-c', SHELL]
    )


def test_missing_app_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert terminal.launch_for(CMD, str(tmp_path / 'Gone.app')) is None
    assert 'Terminal not found' in capsys.readouterr().err
