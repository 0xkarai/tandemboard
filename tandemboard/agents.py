"""Agent CLIs the board can start: how to launch a headless session, read its result and reopen it.

Each adapter turns one `Job` into an argv and knows how to read the log the session leaves behind. The runner does
the rest (queueing, worktrees, moving tasks when a session fails) the same way for every CLI.
"""

import json
import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tandemboard.workflow import CLIS

READ_ONLY_TOOLS = ['Read', 'Grep', 'Glob', 'Bash(tandem *)']
REVIEW_TOOLS = [
    *READ_ONLY_TOOLS,
    'Skill',
    'Bash(git diff *)',
    'Bash(git log *)',
    'Bash(git show *)',
    'Bash(git fetch *)',
    'Bash(git status *)',
    'Bash(git rev-parse *)',
    'Bash(git branch *)',
    'Bash(gh *)',
    'Bash(glab *)',
    'Write(.tandem/*)',
]
WRITE_TOOLS = [*READ_ONLY_TOOLS, 'Skill', 'Edit', 'Write', 'Bash(git *)', 'Bash(gh *)', 'Bash(glab *)']


@dataclass
class Job:
    kind: str  # work | review | rework | custom | prioritize
    prompt: str  # what to do now: changes every run
    system: str  # how to behave on this board: the same for every run, so it is cached
    cwd: Path
    session_id: str
    name: str
    write: bool  # may change files and push
    model: str = ''
    budget_usd: float = 0
    extra_tools: list[str] = field(default_factory=list)
    worktree: str = ''  # name of a fresh git worktree for the session ('' = work in cwd)
    home: Path | None = None  # the board's data directory: the agent writes to it through `tandem`
    settings: dict[str, Any] = field(default_factory=dict)  # Claude Code settings for this run only (hooks)


@dataclass
class Outcome:
    result: str
    cost_usd: float | None
    is_error: bool
    session_id: str = ''


def which(cli: str) -> str:
    env = {'claude': 'TANDEM_CLAUDE_BIN', 'codex': 'TANDEM_CODEX_BIN'}[cli]
    return os.environ.get(env) or cli


def available(cli: str) -> bool:
    return shutil.which(which(cli)) is not None


def installed() -> list[str]:
    return [c for c in CLIS if available(c)]


def tail(log: Path, lines: int = 5) -> str:
    try:
        return '\n'.join(log.read_text(encoding='utf-8', errors='replace').strip().splitlines()[-lines:])
    except OSError:
        return ''


class Claude:
    name = 'claude'
    own_worktree = True  # `--worktree` creates and cleans it up

    def argv(self, job: Job) -> list[str]:
        smart = job.settings.get('_permission_mode', 'auto')
        denied: list[str] = []
        if job.write:
            tools, mode = WRITE_TOOLS + job.extra_tools, smart
        elif job.kind == 'custom':  # checks that only read may still run tests and linters: no file edits
            tools, mode, denied = REVIEW_TOOLS[:-1] + job.extra_tools, smart, ['Edit', 'Write', 'NotebookEdit']
        elif job.kind == 'review':
            tools, mode = REVIEW_TOOLS, 'dontAsk'
        else:
            tools, mode = READ_ONLY_TOOLS, 'dontAsk'
        argv = [which('claude'), '-p', job.prompt, '--append-system-prompt', job.system]
        argv += ['--session-id', job.session_id, '-n', job.name, '--output-format', 'json']
        argv += ['--permission-mode', mode, '--allowedTools', *tools]
        if denied:
            argv += ['--disallowedTools', *denied]
        if job.home:
            argv += ['--add-dir', str(job.home)]
        settings = {k: v for k, v in job.settings.items() if not k.startswith('_')}
        if settings:
            argv += ['--settings', json.dumps(settings)]
        if job.model:
            argv += ['--model', job.model]
        if job.budget_usd:
            argv += ['--max-budget-usd', str(job.budget_usd)]
        if job.worktree:
            argv += ['--worktree', job.worktree]
        return argv

    def read(self, log: Path, session_id: str) -> Outcome:
        """`--output-format json` prints one JSON object at the end: result, total_cost_usd, is_error."""
        try:
            lines = log.read_text(encoding='utf-8', errors='replace').strip().splitlines()
        except OSError:
            return Outcome('', None, True, session_id)
        for line in reversed(lines):
            line = line.strip()
            if not line.startswith('{'):
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            return Outcome(
                str(data.get('result') or ''), data.get('total_cost_usd'), bool(data.get('is_error')), session_id
            )
        return Outcome('\n'.join(lines[-5:]), None, True, session_id)

    def resume(self, cwd: str, session_id: str) -> str:
        return f'cd {shlex.quote(cwd)} && claude --resume {session_id}' if session_id else ''


class Codex:
    """`codex exec --json`: JSONL events; the first one carries the thread id, the last message goes to a file."""

    name = 'codex'
    own_worktree = False  # the runner creates a git worktree itself

    def argv(self, job: Job) -> list[str]:
        sandbox = 'workspace-write'  # even a reviewer writes to the board's database through `tandem`
        argv = [which('codex'), 'exec', '--json', '--skip-git-repo-check', '-C', str(job.cwd), '-s', sandbox]
        argv += ['-o', str(self.last_message_file(job)), '-c', 'sandbox_workspace_write.network_access=true']
        for extra in self.writable_dirs(job):
            argv += ['--add-dir', str(extra)]
        if job.model:
            argv += ['-m', job.model]
        return [*argv, f'{job.system}\n\n---\n\n{job.prompt}']

    @staticmethod
    def last_message_file(job: Job) -> Path:
        return (job.home or job.cwd) / 'runs' / f'{job.session_id}.last.txt'

    @staticmethod
    def writable_dirs(job: Job) -> list[Path]:
        dirs = [job.home] if job.home else []
        try:  # commits from a linked worktree write into the main repository's .git
            common = subprocess.run(
                ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                cwd=job.cwd,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            common = ''
        if job.write and common:
            dirs.append(Path(common))
        return [d for d in dirs if d]

    def read(self, log: Path, session_id: str) -> Outcome:
        thread, failed, message, last = '', False, '', ''
        try:
            lines = log.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return Outcome('', None, True, session_id)
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = event.get('type', '')
            if kind == 'thread.started':
                thread = event.get('thread_id', '')
            elif kind in ('turn.failed', 'error'):
                failed = True
                message = (event.get('error') or {}).get('message') or event.get('message') or message
            elif kind == 'item.completed' and (event.get('item') or {}).get('type') == 'agent_message':
                last = event['item'].get('text', '')
        out_file = log.parent / f'run-{log.stem}.last.txt'  # see last_message_file: session id is run-<id>
        if out_file.is_file():
            last = out_file.read_text(encoding='utf-8', errors='replace').strip() or last
        result = last or message or tail(log)
        return Outcome(result, None, failed or not last, thread)

    def resume(self, cwd: str, session_id: str) -> str:
        return f'cd {shlex.quote(cwd)} && codex resume {session_id}' if session_id else ''


ADAPTERS: dict[str, Claude | Codex] = {'claude': Claude(), 'codex': Codex()}


def adapter(cli: str) -> Claude | Codex:
    return ADAPTERS[cli if cli in ADAPTERS else 'claude']


def session_id_from_log(cli: str, log: Path) -> str:
    """Codex picks its own thread id; read it from the first events while the session is still running."""
    if cli != 'codex':
        return ''
    try:
        with log.open(encoding='utf-8', errors='replace') as fh:
            for _, line in zip(range(20), fh, strict=False):
                if '"thread.started"' in line:
                    return str(json.loads(line).get('thread_id', ''))
    except (OSError, json.JSONDecodeError):
        return ''
    return ''


def make_worktree(repo: Path, root: Path, name: str, branch: bool) -> Path:
    """A fresh git worktree for a Codex session (Claude Code makes its own with `--worktree`)."""
    path = root / 'worktrees' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ['git', 'worktree', 'add', str(path)]
    cmd += ['-b', f'tandem/{name}'] if branch else ['--detach']
    subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=60, check=True)
    return path
