"""Terminal windows on Windows: a new console window, a terminal given by its path, or a command with {cmd}.

The tandem command (`set "TANDEM_HOME=…" && "…tandem.exe" run …`) is cmd.exe syntax with quotes inside. A terminal
program (`wt`, `alacritty`) splits its command line with the C runtime rules first, where every `"` toggles quoting,
so nested quotes do not survive it and a space in the board home cuts the command apart. The command therefore goes
into a small `.cmd` script, written right before the window opens, and the window runs `cmd /k "<script>"`: one quoted
path that every program passes on as one argument, and `/k` keeps the window open afterwards.
"""

import hashlib
import sys
import tempfile
from functools import partial
from pathlib import Path

from tandemboard.i18n import tr
from tandemboard.terminal.common import Launch, exec_args


def tandem_command(exe: str, home: Path, args: str) -> str:
    """cmd.exe syntax: no VAR=value prefix, double quotes only."""
    return f'set "TANDEM_HOME={home}" && "{exe}" {args}'


def script_for(command: str) -> Path:
    """Where the script that runs `command` goes: the same command gets the same file."""
    digest = hashlib.sha256(command.encode('utf-8')).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f'tandem-{digest}.cmd'


def write_script(command: str) -> None:
    """`@` keeps the lines out of the window without `echo off`, which would hide the prompt afterwards.

    A script is read in the console code page: `chcp 65001` first, so a non-ASCII user folder reads right; `%` is
    doubled because a script expands `%…%` even inside quotes.
    """
    lines = ['@chcp 65001 >nul', '@' + command.replace('%', '%%')]
    script_for(command).write_text('\r\n'.join(lines) + '\r\n', encoding='utf-8', newline='')


def in_console(command: str) -> str:
    """A cmd.exe that runs the script of `command` and stays open."""
    return f'cmd /k "{script_for(command)}"'


def console(line: str, command: str, quick: bool = False) -> Launch:
    return Launch(line, quick=quick, prepare=partial(write_script, command))


def detected() -> str:
    return 'system'


def custom(command: str, template: str) -> Launch:
    """A command with {cmd} from the setting (`wt -w 0 nt {cmd}`), run by cmd.exe."""
    return console('cmd /c ' + template.replace('{cmd}', in_console(command)), command)


def by_path(command: str, path: Path) -> Launch | None:
    """Windows Terminal (`wt.exe`) takes the command as it is; the others need their flag like on Linux."""
    if not path.is_file():
        print(tr('Terminal not found: {path}', path=str(path)), file=sys.stderr)
        return None
    name = path.stem.lower()  # `alacritty.exe` → `alacritty`
    flags = [] if name == 'wt' else exec_args(name)
    return console(' '.join([f'"{path}"', *flags, in_console(command)]), command)


def by_name(command: str, name: str) -> Launch:
    """A new console window: `start` returns at once, its exit status tells whether the window opened."""
    return console(f'cmd /c start "Tandem" {in_console(command)}', command, quick=True)
