"""Opening a terminal window that runs a `tandem run ID …` command.

Each OS has its own module that knows its terminals: `macos` (Terminal, iTerm, Warp, Ghostty through AppleScript or a
launch link, any other app by its path), `windows` (a new console, a path to a terminal, a command with {cmd}) and
`linux` (the installed terminal emulators). They turn the board setting into a `Launch`; `open_window()` starts it
and waits a moment, so a launcher that fails is reported at once instead of when the runner gives up on the session.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType

from tandemboard.i18n import tr
from tandemboard.terminal import linux, macos, windows
from tandemboard.terminal.common import Launch
from tandemboard.workflow import is_terminal_path

__all__ = ['Launch', 'attach_command', 'detected_terminal', 'follow_command', 'launch_for', 'open_window']

QUICK_WAIT = 10.0  # `open`/`osascript` hand the window to the app and exit; longer would stall the runner loop
START_WAIT = 1.0  # a terminal program keeps running: if it is still there after this, its window is open


def system() -> ModuleType:
    """The module for the OS the board runs on."""
    if sys.platform == 'darwin':
        return macos
    if sys.platform == 'win32':
        return windows
    return linux


def tandem_command(run_id: int, home: Path, flag: str) -> str:
    tandem = Path(sys.argv[0]).resolve()
    exe = str(tandem) if tandem.name.startswith('tandem') and tandem.exists() else 'tandem'
    return system().tandem_command(exe, home, f'run {run_id} {flag}')


def follow_command(run_id: int, home: Path) -> str:
    return tandem_command(run_id, home, '--follow')


def attach_command(run_id: int, home: Path) -> str:
    return tandem_command(run_id, home, '--attach')


def detected_terminal() -> str:
    """The terminal `tandem serve` was started from: what the setting `auto` opens."""
    return system().detected()


def launch_for(command: str, terminal: str = 'auto') -> Launch | None:
    """How to open a terminal window running `command`.

    `terminal` is the board setting: auto | terminal | iterm | warp | ghostty | a path to a terminal app or program |
    a command with {cmd}. With auto, the `TANDEM_TERMINAL` variable may name one, else the terminal the board was
    started from is used.
    """
    os_part = system()
    choice = terminal if terminal and terminal != 'auto' else os.environ.get('TANDEM_TERMINAL', '') or 'auto'
    if '{cmd}' in choice:
        return os_part.custom(command, choice)
    if is_terminal_path(choice):
        found = os_part.by_path(command, Path(choice).expanduser())
        if not isinstance(found, str):
            return found
        choice = found  # a macOS app the board drives by name
    return os_part.by_name(command, choice.lower() if choice != 'auto' else os_part.detected())


def open_window(command: str, terminal: str = 'auto') -> bool:
    """Open the window; False (with the reason on stderr) when the launcher could not be started or failed."""
    launch = launch_for(command, terminal)
    if launch is None:
        return False
    with tempfile.TemporaryFile(mode='w+', encoding='utf-8', errors='replace') as err:
        try:
            if launch.prepare:
                launch.prepare()
            proc = subprocess.Popen(launch.argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
        except OSError as e:
            print(tr('Could not open a terminal window: {error}', error=str(e)), file=sys.stderr)
            return False
        try:
            code = proc.wait(timeout=QUICK_WAIT if launch.quick else START_WAIT)
        except subprocess.TimeoutExpired:  # a terminal that runs, or macOS still asking whether the board may drive it
            return True
        if code == 0:
            return True
        err.seek(0)
        reason = ' '.join(err.read().split()) or tr('exit code {code}', code=code)
    print(tr('Could not open a terminal window: {error}', error=reason), file=sys.stderr)
    return False
