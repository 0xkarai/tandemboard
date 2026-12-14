"""Git working copies of board sessions: creating one, checking what a session left in it, removing it.

Claude Code makes its own (`claude --worktree NAME`, under the project's `.claude/worktrees`) and keeps it when the
session committed something. For the other agents the board makes them under `<board>/worktrees/<run name>`. Either
kind is removed by the runner's sweep once the session is long over and nothing would be lost.
"""

import shutil
import subprocess
from pathlib import Path
from typing import Any

FOLDER = 'worktrees'  # under the board's data directory


def git(cwd: Path, *args: str) -> str:
    """Output of a git command in cwd, '' when it fails (not a repository, git missing)."""
    try:
        out = subprocess.run(
            ['git', *args], cwd=cwd, capture_output=True, text=True, timeout=20, check=False, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    return out.stdout.strip() if out.returncode == 0 else ''


def make(repo: Path, root: Path, name: str, branch: bool) -> Path:
    """A fresh git worktree `<root>/worktrees/<name>`, on a new branch `tandem/<name>` or detached at HEAD.
    Raises OSError or subprocess.SubprocessError when git fails."""
    path = root / FOLDER / name
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ['git', 'worktree', 'add', str(path)]
    cmd += ['-b', f'tandem/{name}'] if branch else ['--detach']
    subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=60, check=True)
    return path


def copy_rules(src: Path, dst: Path) -> None:
    """The project's rules files (`.tandem/*.md`, often not committed) for a session that works in a worktree:
    copies the ones `dst` does not have yet."""
    folder = src / '.tandem'
    if not folder.is_dir():
        return
    for rules in sorted(folder.glob('*.md')):
        target = dst / '.tandem' / rules.name
        if rules.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(rules, target)


def drop(repo: Path, path: Path) -> None:
    """Remove a throwaway worktree (a read-only session's copy) whatever is in it; best effort (a process still in
    it on Windows keeps its files)."""
    subprocess.run(
        ['git', 'worktree', 'remove', '--force', str(path)],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
        subprocess.run(['git', 'worktree', 'prune'], cwd=repo, capture_output=True, timeout=60, check=False)


def leftovers(cwd: Path) -> dict[str, Any]:
    """What a session left in its working copy: branch, changed files not committed, commits not pushed
    to any remote. Empty when cwd is not a git working copy."""
    if not cwd.is_dir() or not git(cwd, 'rev-parse', '--is-inside-work-tree'):
        return {}
    changed = [line for line in git(cwd, 'status', '--porcelain').splitlines() if line.strip()]
    unpushed = git(cwd, 'rev-list', '--count', 'HEAD', '--not', '--remotes')
    return {
        'branch': git(cwd, 'rev-parse', '--abbrev-ref', 'HEAD'),
        'changed': len(changed),
        'unpushed': int(unpushed) if unpushed.isdigit() else 0,
    }


def inside(path: Path, folder: Path) -> bool:
    """Whether the working copy sits right in `folder`, one of the places sessions' worktrees are kept."""
    try:
        return path.resolve().parent == folder.resolve()
    except OSError:
        return False


def remove_if_clean(path: Path, folder: Path) -> Path | None:
    """Remove a session's working copy in `folder` (`<board>/worktrees` or a CLI's own, like `.claude/worktrees`),
    if everything in it is committed and pushed. The branch stays. Returns the main checkout of the repository
    (where the session can still be resumed), None if it was kept."""
    if not inside(path, folder):
        return None
    left = leftovers(path)
    if not left or left['changed'] or left['unpushed']:
        return None
    listing = git(path, 'worktree', 'list', '--porcelain').splitlines()
    main = Path(listing[0].removeprefix('worktree ')) if listing and listing[0].startswith('worktree ') else None
    if main is None or main.resolve() == path.resolve():
        return None
    # without --force git refuses a working copy with changes: a last guard if something was written meanwhile
    try:
        done = subprocess.run(
            ['git', 'worktree', 'remove', str(path)],
            cwd=main,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return main if done.returncode == 0 else None


def run_id_of(path: Path) -> int | None:
    """The run a session's working copy belongs to: its name ends with the run id (see `runner.run_name`)."""
    tail = path.name.rsplit('-', 1)[-1]
    return int(tail) if tail.isdigit() else None
