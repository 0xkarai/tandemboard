"""Terminal windows on Windows: a new console window, a terminal given by its path, or a command with {cmd}.

cmd.exe does not read Python's argument quoting (`\\"`), so launches are command lines written out in full. The
tandem command (`set "TANDEM_HOME=…" && "…tandem.exe" run …`) goes to `cmd /k "…"`: inside the outer quotes its
`&&` belongs to that cmd, not to the one that starts the window, and `/k` keeps the window open afterwards.
"""

import sys
from pathlib import Path

from tandemboard.i18n import tr
from tandemboard.terminal.common import Launch, exec_args


def tandem_command(exe: str, home: Path, args: str) -> str:
    """cmd.exe syntax: no VAR=value prefix, double quotes only."""
    return f'set "TANDEM_HOME={home}" && "{exe}" {args}'


def in_console(command: str) -> str:
    """`command` run by a cmd.exe that stays open; cmd drops the outer quotes, the inner ones stay."""
    return f'cmd /k "{command}"'


def detected() -> str:
    return 'system'


def custom(command: str, template: str) -> Launch:
    """A command with {cmd} from the setting (`wt -w 0 nt {cmd}`), run by cmd.exe."""
    return Launch('cmd /c ' + template.replace('{cmd}', in_console(command)))


def by_path(command: str, path: Path) -> Launch | None:
    """Windows Terminal (`wt.exe`) takes the command as it is; the others need their flag like on Linux."""
    if not path.is_file():
        print(tr('Terminal not found: {path}', path=str(path)), file=sys.stderr)
        return None
    name = path.stem.lower()  # `alacritty.exe` → `alacritty`
    flags = [] if name == 'wt' else exec_args(name)
    return Launch(' '.join([f'"{path}"', *flags, in_console(command)]))


def by_name(command: str, name: str) -> Launch:
    """A new console window: `start` returns at once, its exit status tells whether the window opened."""
    return Launch(f'cmd /c start "Tandem" {in_console(command)}', quick=True)
