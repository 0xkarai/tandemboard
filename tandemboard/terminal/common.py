"""What the per-OS terminal modules share."""

from collections.abc import Callable
from dataclasses import dataclass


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
