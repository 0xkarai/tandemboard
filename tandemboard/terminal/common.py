"""What the per-OS terminal modules share."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Launch:
    """A process that opens a terminal window.

    `argv` is a list, or on Windows the command line as it is (cmd.exe has its own quoting). `quick` launchers hand
    the window to an app and exit: their exit status tells whether it opened. `prepare` runs right before the start
    (Warp needs a launch configuration written).
    """

    argv: list[str] | str
    quick: bool = False
    prepare: Callable[[], None] | None = None


# how a terminal program takes the command to run in its window; the others take `-e`
EXEC_ARGS = {'gnome-terminal': ['--'], 'kitty': [], 'wezterm': ['start', '--'], 'wezterm-gui': ['start', '--']}


def exec_args(name: str) -> list[str]:
    return EXEC_ARGS.get(name, ['-e'])


class System(Protocol):
    """What each OS module (`macos`, `linux`, `windows`) provides."""

    def tandem_command(self, exe: str, home: Path, args: str) -> str: ...

    def detected(self) -> str: ...

    def custom(self, command: str, template: str) -> Launch: ...

    def by_path(self, command: str, path: Path) -> Launch | str | None: ...

    def by_name(self, command: str, name: str) -> Launch | None: ...
