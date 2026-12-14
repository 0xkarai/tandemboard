"""Git questions the board asks about a directory, and which project a directory belongs to."""

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from tandemboard.i18n import tr

if TYPE_CHECKING:
    from tandemboard.db import Board


def git(cwd: Path | None, *args: str, timeout: float = 5) -> str:
    """Output of a git command, or '' when git is missing, fails or takes too long."""
    try:
        res = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ''
    return res.stdout.strip() if res.returncode == 0 else ''


def common_dir(cwd: Path | None = None) -> Path | None:
    """The repository's shared .git directory; for a linked worktree it is the main repository's one."""
    out = git(cwd, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    return Path(out) if out else None


def main_root(cwd: Path | None = None) -> Path | None:
    """Root of the main repository for a directory (a worktree resolves to its main repository)."""
    common = common_dir(cwd)
    if common is None:
        return None
    return common.parent if common.name == '.git' else common


def branch(cwd: Path | None = None) -> str:
    return git(cwd, 'rev-parse', '--abbrev-ref', 'HEAD')


def detect(board: 'Board', cwd: Path | None = None) -> dict[str, str]:
    """Project and component of a directory, and where they came from: env, a linked directory, git."""
    if env := os.environ.get('TANDEM_PROJECT'):
        return {'project': env, 'component': os.environ.get('TANDEM_COMPONENT', ''), 'source': 'TANDEM_PROJECT'}
    here = (cwd or Path.cwd()).resolve()
    root = main_root(here)
    if link := board.project_for_paths([here] + ([root.resolve()] if root else [])):
        source = tr('linked directory {path}', path=link['path'])
        return {'project': link['project'], 'component': link['component'], 'source': source}
    if root:
        return {'project': root.name, 'component': '', 'source': tr('git repository {path}', path=root)}
    return {'project': '', 'component': '', 'source': ''}
