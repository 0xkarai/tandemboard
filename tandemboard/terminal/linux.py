"""Terminal windows on Linux and other POSIX systems: the installed terminal emulators."""

import os
import shutil
import sys
from pathlib import Path

from tandemboard.i18n import tr
from tandemboard.terminal import posix
from tandemboard.terminal.common import Launch

tandem_command = posix.tandem_command
custom = posix.custom

# tried in this order when the setting names none of them (or Ghostty is missing)
EMULATORS: tuple[tuple[str, list[str]], ...] = (
    ('x-terminal-emulator', ['-e']),
    ('gnome-terminal', ['--']),
    ('konsole', ['-e']),
    ('kitty', []),
    ('alacritty', ['-e']),
    ('ghostty', ['-e']),
    ('xterm', ['-e']),
)


def detected() -> str:
    if os.environ.get('TERM_PROGRAM', '') == 'ghostty' and shutil.which('ghostty'):
        return 'ghostty'
    return 'system'


def by_path(command: str, path: Path) -> Launch | None:
    if not path.is_file():
        print(tr('Terminal not found: {path}', path=str(path)), file=sys.stderr)
        return None
    return posix.program(path, command)


def by_name(command: str, name: str) -> Launch | None:
    shell = posix.keep_shell(command)
    if name == 'ghostty':
        if shutil.which('ghostty'):
            return Launch(['ghostty', '-e', 'sh', '-c', shell])
        print(tr('Ghostty is not installed; using another terminal.'), file=sys.stderr)
    for term, flag in EMULATORS:
        if shutil.which(term):
            return Launch([term, *flag, 'sh', '-c', shell])
    print(tr('No terminal emulator found; set one in the settings.'), file=sys.stderr)
    return None
