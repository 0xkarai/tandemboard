"""Terminal windows on macOS: Terminal, iTerm and Ghostty through AppleScript, Warp through a launch link, any other
terminal app by its path."""

import contextlib
import hashlib
import json
import os
import plistlib
import sys
import time
import urllib.parse
from pathlib import Path

from tandemboard.i18n import tr
from tandemboard.terminal import posix
from tandemboard.terminal.common import Launch

tandem_command = posix.tandem_command
custom = posix.custom

# apps the board drives by name (AppleScript or a launch link), wherever they are installed
APPS = {'terminal': 'terminal', 'iterm': 'iterm', 'iterm2': 'iterm', 'warp': 'warp', 'ghostty': 'ghostty'}


def detected() -> str:
    """The terminal `tandem serve` was started from: on macOS that is the one the human uses."""
    program = os.environ.get('TERM_PROGRAM', '')
    return {'WarpTerminal': 'warp', 'iTerm.app': 'iterm', 'ghostty': 'ghostty'}.get(program, 'terminal')


def applescript(text: str) -> str:
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def osascript(script: str) -> Launch:
    return Launch(['osascript', '-e', script], quick=True)


def terminal_script(command: str) -> str:
    return f'tell application "Terminal"\nactivate\ndo script {applescript(command)}\nend tell'


def iterm_script(command: str) -> str:
    """Typed into the human's own shell, like Terminal's `do script`: the window stays open afterwards.

    Always our own new window: after a launch `current window` may be a restored session that is still running a
    program. A just-launched iTerm first opens its startup/restored windows; wait for them so ours opens on top. That
    may leave an empty startup window, which is safer than typing into an old one.
    """
    return (
        'set fresh to not (application "iTerm" is running)\n'
        'tell application "iTerm"\nactivate\n'
        'if fresh then\nrepeat 50 times\nif (count of windows) > 0 then exit repeat\ndelay 0.1\nend repeat\n'
        'end if\n'
        'set w to (create window with default profile)\n'
        f'tell current session of w to write text {applescript(command)}\nend tell'
    )


def ghostty_script(command: str) -> str:
    """AppleScript for a new Ghostty window (Ghostty 1.3+) that types `command` into the human's shell.

    Like Terminal and iTerm the command goes into a shell, so the window stays open after it ends.
    """
    return (
        'tell application "Ghostty"\nactivate\n'
        'set cfg to new surface configuration\n'
        f'set initial input of cfg to {applescript(command)} & linefeed\n'
        'new window with configuration cfg\nend tell'
    )


def warp_name(command: str) -> str:
    return f'tandem-{hashlib.sha1(command.encode()).hexdigest()[:10]}'


def write_warp_config(command: str) -> None:
    """Warp runs commands only from a launch configuration: write one per command, to be opened by its name.

    Warp finds a configuration from a `warp://launch/<name>` link by the `name` inside the file; it does not accept
    an absolute path there ("couldn't turn launch link into path").
    """
    folder = Path.home() / '.warp' / 'launch_configurations'
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob('tandem-*.yaml'):  # launched long ago
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
    name = warp_name(command)
    (folder / f'{name}.yaml').write_text(
        f'---\nname: {name}\nwindows:\n  - tabs:\n      - title: Tandem\n        layout:\n'
        f'          cwd: {json.dumps(str(Path.home()))}\n          commands:\n            - exec: {json.dumps(command)}\n',
        encoding='utf-8',
    )


def warp(command: str) -> Launch:
    link = f'warp://launch/{urllib.parse.quote(warp_name(command))}'
    return Launch(['open', link], quick=True, prepare=lambda: write_warp_config(command))


def by_name(command: str, name: str) -> Launch:
    if name == 'warp':
        return warp(command)
    if name == 'ghostty':
        return osascript(ghostty_script(command))
    if name == 'iterm':
        return osascript(iterm_script(command))
    return osascript(terminal_script(command))


def app_bundle(path: Path) -> Path | None:
    """The `.app` a path is or lies in (`/Applications/kitty.app/Contents/MacOS/kitty` → `kitty.app`)."""
    return next((p for p in (path, *path.parents) if p.suffix.lower() == '.app'), None)


def bundle_executable(app: Path) -> Path | None:
    """The program inside a macOS app, from its Info.plist."""
    with contextlib.suppress(OSError, ValueError, plistlib.InvalidFileException):
        with (app / 'Contents' / 'Info.plist').open('rb') as f:
            name = str(plistlib.load(f).get('CFBundleExecutable') or '')
        if name and (app / 'Contents' / 'MacOS' / name).is_file():
            return app / 'Contents' / 'MacOS' / name
    return None


def by_path(command: str, path: Path) -> Launch | str | None:
    """A terminal given by its path. A known app gives its name (handled like the setting)."""
    app = app_bundle(path)
    if app is None:
        # a link into an app (Homebrew's `/opt/homebrew/bin/ghostty` → `Ghostty.app/Contents/MacOS/ghostty`)
        with contextlib.suppress(OSError, RuntimeError):
            app = app_bundle(path.resolve())
    if app is not None:
        known = APPS.get(app.stem.lower().replace(' ', ''))
        if known:
            return known
        program = path if path.is_file() and path != app else bundle_executable(app)
    else:
        program = path if path.is_file() else None
    if program is None:
        print(tr('Terminal not found: {path}', path=str(path)), file=sys.stderr)
        return None
    return posix.program(program, command)
