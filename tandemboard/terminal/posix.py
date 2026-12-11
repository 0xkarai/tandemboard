"""What macOS and Linux share: the POSIX shell."""

import shlex
from pathlib import Path

from tandemboard.terminal.common import Launch, exec_args


def tandem_command(exe: str, home: Path, args: str) -> str:
    return f'TANDEM_HOME={shlex.quote(str(home))} {shlex.quote(exe)} {args}'


def custom(command: str, template: str) -> Launch:
    """A command with {cmd} from the setting: run by the shell, `command` as one argument."""
    return Launch(['/bin/sh', '-c', template.replace('{cmd}', shlex.quote(command))])


def keep_shell(command: str) -> str:
    """`command`, then the human's shell, so the window stays open after it ends."""
    return f'{command}; exec $SHELL'


def program(path: Path, command: str) -> Launch:
    """A terminal program given by its path, with the flag it takes the command after."""
    return Launch([str(path), *exec_args(path.name.lower()), 'sh', '-c', keep_shell(command)])
