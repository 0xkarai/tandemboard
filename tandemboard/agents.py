"""Agent CLIs the board can start: how to launch a headless session, read its result and reopen it.

Each adapter turns one `Job` into an argv and knows how to read the log the session leaves behind. The runner does
the rest (queueing, worktrees, moving tasks when a session fails) the same way for every CLI.
"""

import json
import os
import shlex
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from tandemboard import gitutil, worktrees
from tandemboard.i18n import tr
from tandemboard.models import Run
from tandemboard.workflow import CLIS

STOP_HOOK = 'tandem hook stop'

READ_ONLY_TOOLS = ['Read', 'Grep', 'Glob', 'Bash(tandem *)']
# Read-only shell commands. In dontAsk mode a compound command (`a && b; c`) runs only if every part is allowed,
# so the usual reading helpers are listed too, not just git.
READ_BASH = [
    f'Bash({cmd} *)'
    for cmd in (
        'git diff',
        'git log',
        'git show',
        'git fetch',
        'git status',
        'git rev-parse',
        'git branch',
        'git grep',
        'git ls-files',
        'git cat-file',
        'git blame',
        'git merge-base',
        'cat',
        'head',
        'tail',
        'wc',
        'echo',
        'grep',
        'rg',
        'ls',
    )
]
# The reviewer may write the project's review rules. `Write(.tandem/*)` is silently ignored by Claude Code:
# file rules are Edit rules (they cover Write too) with paths relative to the session's folder.
RULES_WRITE = 'Edit(./.tandem/**)'
REVIEW_TOOLS = [*READ_ONLY_TOOLS, 'Skill', *READ_BASH, 'Bash(gh *)', 'Bash(glab *)']
WRITE_TOOLS = [*READ_ONLY_TOOLS, 'Skill', 'Edit', 'Write', 'Bash(git *)', 'Bash(gh *)', 'Bash(glab *)']
# Denied in every board session, whatever the allowed list or the permission mode says: the human merges.
# Rules match the command text (`*` = anything), so a raw API call written another way is not caught: a reviewer
# token with comment rights only (permissions.REVIEW_TOKENS) is the hard limit.
DENY_MERGE = [
    'Bash(gh pr merge)',
    'Bash(gh pr merge *)',
    'Bash(glab mr merge)',
    'Bash(glab mr merge *)',
    # Only the endpoints that land a PR: a comment or a query that merely mentions the word must still go through.
    'Bash(gh api *pulls/*/merge)',
    'Bash(gh api *pulls/*/merge *)',
    'Bash(gh api *repos/*/merges)',
    'Bash(gh api *repos/*/merges *)',
    'Bash(gh api *mergePullRequest*)',
    'Bash(gh api *enablePullRequestAutoMerge*)',
    'Bash(glab api */merge)',
    'Bash(glab api */merge *)',
]
# Denied in sessions that must not change the code or the merge request: review, prioritization, read-only steps.
# Each command has a bare form and a form with arguments: `gh pr review --approve` approves the current branch's PR.
DENY_PUSH = [
    'Bash(git push)',
    'Bash(git push *)',
    'Bash(git commit)',
    'Bash(git commit *)',
    'Bash(gh pr review --approve*)',
    'Bash(gh pr review * --approve*)',
    'Bash(gh pr review -a)',
    'Bash(gh pr review -a *)',
    'Bash(gh pr review * -a)',
    'Bash(gh pr review * -a *)',
    'Bash(gh api *APPROVE*)',
    'Bash(gh pr close)',
    'Bash(gh pr close *)',
    'Bash(gh pr ready)',
    'Bash(gh pr ready *)',
    'Bash(gh pr edit)',
    'Bash(gh pr edit *)',
    'Bash(glab mr approve)',
    'Bash(glab mr approve *)',
    'Bash(glab mr close)',
    'Bash(glab mr close *)',
    'Bash(glab mr update)',
    'Bash(glab mr update *)',
    'Bash(glab api */approve*)',
    'NotebookEdit',
]


@dataclass
class Job:
    kind: str  # work | review | rework | custom | prioritize
    prompt: str  # what to do now: changes every run
    system: str  # how to behave on this board: the same for every run, so it is cached
    cwd: Path
    session_id: str  # '' when the CLI picks its own id (Codex): read from the log then
    name: str
    write: bool  # may change files and push
    model: str = ''
    budget_usd: float = 0
    extra_tools: list[str] = field(default_factory=list)
    worktree: str = ''  # name of a fresh git worktree for the session ('' = work in cwd)
    copy: str = ''  # name of a throwaway worktree for a session that must not change the code, if the CLI needs one
    home: Path | None = None  # the board's data directory: the agent writes to it through `tandem`
    settings: dict[str, Any] = field(default_factory=dict)  # Claude Code settings for this run only (hooks)
    command: list[str] = field(default_factory=list)  # how to start the CLI ([] = the default, see `command`)
    log: Path | None = None  # where a headless session writes its events
    max_turns: int = 0  # 0 = no limit (Claude Code only)


@dataclass
class Outcome:
    result: str
    cost_usd: float | None
    is_error: bool
    session_id: str = ''


class LaunchError(Exception):
    """A session cannot start; the message is for the human (already translated)."""


class Adapter(Protocol):
    """What the runner needs from an agent CLI. Everything that differs between CLIs lives behind it."""

    name: str
    label: str  # for the human: Settings, `tandem permissions`

    def new_session_id(self) -> str:
        """The id to start a session with, '' if the CLI picks its own (see `session_id_from_log`)."""
        ...

    def prepare(self, job: Job) -> None:
        """Get the job ready before it starts: hooks, a working copy. Raises LaunchError."""
        ...

    def argv(self, job: Job, interactive: bool = False) -> list[str]: ...

    def read(self, log: Path, session_id: str) -> Outcome:
        """The result of a headless session from its log."""
        ...

    def session_id_from_log(self, log: Path) -> str:
        """The session id the CLI chose, from the first events of a running session ('' if not known yet)."""
        ...

    def transcript(self, session_id: str) -> Path | None:
        """Where an interactive session writes its steps, if the CLI keeps them in a file the board can read."""
        ...

    def last_message(self, run: Run) -> str:
        """The agent's last words in a finished interactive session ('' if not known)."""
        ...

    def workdir(self, cwd: str, worktree: str) -> Path | None:
        """The folder a session started in `cwd` really worked in, if the CLI made its own worktree named `worktree`
        there and it is still there; None if the session worked in `cwd`."""
        ...

    def worktrees_dir(self, cwd: Path) -> Path | None:
        """The folder the CLI keeps its own worktrees in for sessions started in `cwd`; None if the board makes them
        (`<board>/worktrees`, see `worktrees.make`)."""
        ...

    def resume(self, cwd: str, session_id: str, custom: str = '') -> str: ...

    def resume_argv(self, session_id: str, custom: str = '') -> list[str]: ...


def split_command(text: str) -> list[str]:
    """A command line the human typed (`~/.claude/local/claude`, `npx @openai/codex`) as argv.
    Raises ValueError on unbalanced quotes."""
    if os.name == 'nt':  # keep backslashes in Windows paths, drop the quotes around words
        parts = [p.strip('"') for p in shlex.split(text, posix=False)]
    else:
        parts = shlex.split(text)
    return [os.path.expanduser(parts[0]), *parts[1:]] if parts else []


def command(cli: str, custom: str = '') -> list[str]:
    """How to start an agent CLI: $TANDEM_CLAUDE_BIN / $TANDEM_CODEX_BIN / $TANDEM_KIMI_BIN, else the command from the
    settings (`agent.commands`, for a CLI behind an alias or a wrapper), else its usual name on PATH."""
    env = f'TANDEM_{cli.upper()}_BIN'
    if os.environ.get(env):
        return [os.environ[env]]
    try:
        return split_command(custom) or [cli]
    except ValueError:
        return [cli]


def available(cli: str, custom: str = '') -> bool:
    return shutil.which(command(cli, custom)[0]) is not None


def installed(commands: dict[str, str] | None = None) -> list[str]:
    return [c for c in CLIS if available(c, (commands or {}).get(c, ''))]


def shell_join(argv: list[str]) -> str:
    """A command for the human to paste into a terminal."""
    if os.name == 'nt':
        return ' '.join(f'"{a}"' if ' ' in a else a for a in argv)
    return shlex.join(argv)


def tail(log: Path, lines: int = 5) -> str:
    try:
        return '\n'.join(log.read_text(encoding='utf-8', errors='replace').strip().splitlines()[-lines:])
    except OSError:
        return ''


def board_worktree(job: Job) -> None:
    """For a CLI without worktrees of its own: a job that writes for a task gets a fresh git worktree from the board,
    a job that must not change the code a throwaway copy (`job.copy`). Either way the project's uncommitted rules
    files come along. Raises LaunchError."""
    name = job.worktree or job.copy
    if not name:
        return
    try:
        if job.home is None:
            raise OSError('no board directory')
        repo = job.cwd
        job.cwd = worktrees.make(repo, job.home, name, branch=bool(job.worktree) and job.kind == 'work')
        worktrees.copy_rules(repo, job.cwd)
    except (OSError, subprocess.SubprocessError) as exc:
        if job.kind == 'prioritize' and job.home is not None:
            job.cwd = job.home  # not a git repository: order the tasks without the code at hand
            return
        raise LaunchError(tr('Could not create a git worktree: {error}', error=exc)) from exc


def stop_hook_settings() -> dict[str, Any]:
    """Claude Code settings for one run: before the session stops, `tandem hook stop` checks it reported."""
    return {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': STOP_HOOK, 'timeout': 30}]}]}}


class Claude:
    """Claude Code: the board picks the session id; `--worktree` makes (and cleans up) the session's working copy."""

    name = 'claude'
    label = 'Claude Code'

    def new_session_id(self) -> str:
        return str(uuid.uuid4())

    def prepare(self, job: Job) -> None:
        """The stop hook; `--worktree` (see argv) makes the working copy. A read-only session stays in the checkout:
        its deny rules keep it from changing anything (`job.copy` is not needed)."""
        job.settings.update(stop_hook_settings())

    def argv(self, job: Job, interactive: bool = False) -> list[str]:
        """Headless (`-p`, stream-json log) or, with `interactive`, the usual Claude Code screen for a terminal window."""
        smart = job.settings.get('_permission_mode', 'auto')
        denied = list(DENY_MERGE)
        if job.write:
            tools, mode = WRITE_TOOLS + job.extra_tools, smart
        elif job.kind == 'custom':  # checks that only read may still run tests and linters: no file edits
            tools, mode = REVIEW_TOOLS + job.extra_tools, smart
            denied += ['Edit', 'Write', *DENY_PUSH]
        elif job.kind == 'review':
            tools, mode = [*REVIEW_TOOLS, RULES_WRITE, *job.extra_tools], 'dontAsk'
            denied += DENY_PUSH
        else:
            tools, mode = READ_ONLY_TOOLS, 'dontAsk'
            denied += DENY_PUSH
        if interactive and mode == 'dontAsk':
            mode = 'default'  # the human is watching: ask them instead of refusing silently
        # the prompt goes first: --allowedTools takes every argument after it
        cmd = job.command or command('claude')
        argv = [*cmd, job.prompt] if interactive else [*cmd, '-p', job.prompt]
        argv += ['--append-system-prompt', job.system, '--session-id', job.session_id, '-n', job.name]
        if not interactive:  # stream-json writes every step to the log as it happens, so it can be followed live
            argv += ['--output-format', 'stream-json', '--verbose']
        argv += ['--permission-mode', mode, '--allowedTools', *tools]
        argv += ['--disallowedTools', *denied]
        if job.home:
            argv += ['--add-dir', str(job.home)]
        settings = {k: v for k, v in job.settings.items() if not k.startswith('_')}
        if settings:
            argv += ['--settings', json.dumps(settings)]
        if job.model:
            argv += ['--model', job.model]
        if job.budget_usd and not interactive:  # print mode only
            argv += ['--max-budget-usd', str(job.budget_usd)]
        if job.worktree:
            argv += ['--worktree', job.worktree]
        if job.max_turns and not interactive:
            argv += ['--max-turns', str(job.max_turns)]
        return argv

    def session_id_from_log(self, log: Path) -> str:
        return ''  # known from the start

    def last_message(self, run: Run) -> str:
        return self.last_words(self.transcript(run.get('session_id') or ''))

    def workdir(self, cwd: str, worktree: str) -> Path | None:
        """The worktree `claude --worktree NAME` made for a session, if it is still there."""
        if not cwd or not worktree:
            return None
        path = self.worktrees_dir(Path(cwd)) / worktree
        return path if path.is_dir() else None

    def worktrees_dir(self, cwd: Path) -> Path:
        return cwd / '.claude' / 'worktrees'

    @staticmethod
    def transcript(session_id: str) -> Path | None:
        """Claude Code keeps every session as ~/.claude/projects/<folder>/<session id>.jsonl."""
        if not session_id:
            return None
        root = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects'
        return next(iter(sorted(root.glob(f'*/{session_id}.jsonl'))), None)

    @staticmethod
    def last_words(transcript: Path | None) -> str:
        """The agent's last words in a transcript: the result of an interactive session."""
        try:
            lines = transcript.read_text(encoding='utf-8', errors='replace').splitlines() if transcript else []
        except OSError:
            return ''
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or event.get('type') != 'assistant':
                continue
            parts = (event.get('message') or {}).get('content') or []
            text = '\n'.join(p.get('text', '') for p in parts if isinstance(p, dict) and p.get('type') == 'text')
            if text.strip():
                return text.strip()
        return ''

    def read(self, log: Path, session_id: str) -> Outcome:
        """The last event of `--output-format stream-json` (and the only one of `json`) is the result."""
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
            if data.get('type', 'result') != 'result' or 'result' not in data and 'is_error' not in data:
                continue  # a step of a session that died before its result
            return Outcome(
                str(data.get('result') or ''), data.get('total_cost_usd'), bool(data.get('is_error')), session_id
            )
        return Outcome(tail(log), None, True, session_id)

    def resume(self, cwd: str, session_id: str, custom: str = '') -> str:
        if not session_id:
            return ''
        return f'cd {shlex.quote(cwd)} && {shell_join(self.resume_argv(session_id, custom))}'

    def resume_argv(self, session_id: str, custom: str = '') -> list[str]:
        return [*command('claude', custom), '--resume', session_id]


class Codex:
    """`codex exec --json`: JSONL events; the first one carries the thread id, the last message goes to a file."""

    name = 'codex'
    label = 'Codex'

    def new_session_id(self) -> str:
        return ''  # Codex picks the thread id itself: see session_id_from_log

    def prepare(self, job: Job) -> None:
        """A job that writes for a task gets a fresh git worktree from the board (Codex has no `--worktree`).
        Codex cannot be kept out of the folder it works in: a session that must not change the code gets a
        throwaway copy (`job.copy`), whose commits would fail (the repository's .git is not writable for it)."""
        board_worktree(job)

    def argv(self, job: Job, interactive: bool = False) -> list[str]:
        sandbox = 'workspace-write'  # even a reviewer writes to the board's database through `tandem`
        if interactive:  # the Codex screen; `notify` reports every finished turn to the board
            argv = [*(job.command or command('codex')), '-C', str(job.cwd), '-s', sandbox]
            argv += ['-c', 'notify=["tandem", "hook", "codex-turn"]']
        else:
            argv = [
                *(job.command or command('codex')),
                'exec',
                '--json',
                '--skip-git-repo-check',
                '-C',
                str(job.cwd),
                '-s',
                sandbox,
            ]
            if job.log:
                argv += ['-o', str(self.last_message_file(job.log))]
        argv += ['-c', 'sandbox_workspace_write.network_access=true']
        for extra in self.writable_dirs(job):
            argv += ['--add-dir', str(extra)]
        if job.model:
            argv += ['-m', job.model]
        return [*argv, f'{job.system}\n\n---\n\n{job.prompt}']

    @staticmethod
    def last_message_file(log: Path) -> Path:
        """`codex exec -o` writes the last message here, next to the run log."""
        return log.with_suffix('.last.txt')

    @staticmethod
    def writable_dirs(job: Job) -> list[Path]:
        dirs = [job.home] if job.home else []
        if job.write and (common := gitutil.common_dir(job.cwd)):  # commits from a worktree write into the main .git
            dirs.append(common)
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
        out_file = self.last_message_file(log)
        if out_file.is_file():
            last = out_file.read_text(encoding='utf-8', errors='replace').strip() or last
        result = last or message or tail(log)
        return Outcome(result, None, failed or not last, thread)

    def session_id_from_log(self, log: Path) -> str:
        """The thread id from the first events, while the session is still running."""
        try:
            with log.open(encoding='utf-8', errors='replace') as fh:
                for _, line in zip(range(20), fh, strict=False):
                    if '"thread.started"' in line:
                        return str(json.loads(line).get('thread_id', ''))
        except (OSError, json.JSONDecodeError):
            return ''
        return ''

    def transcript(self, session_id: str) -> Path | None:
        return None  # an interactive Codex session is followed in its own window only

    def last_message(self, run: Run) -> str:
        return ''  # the notify hook passes it along

    def workdir(self, cwd: str, worktree: str) -> Path | None:
        return None  # the board made the worktree: the session's cwd already is it

    def worktrees_dir(self, cwd: Path) -> Path | None:
        return None

    def resume(self, cwd: str, session_id: str, custom: str = '') -> str:
        if not session_id:
            return ''
        return f'cd {shlex.quote(cwd)} && {shell_join(self.resume_argv(session_id, custom))}'

    def resume_argv(self, session_id: str, custom: str = '') -> list[str]:
        return [*command('codex', custom), 'resume', session_id]


class Kimi:
    """Kimi Code (`kimi -p … --output-format stream-json`): one JSON message per line (`role` assistant, tool or
    meta); the session id comes last, in the `session.resume_hint` message. Print mode runs every tool without
    asking and has no sandbox or command rules: the board gives it a worktree or a throwaway copy, and a job that
    must not change the code needs the human's consent (permissions.KIMI_UNLIMITED). Kimi has no system prompt
    option and no interactive screen that takes a prompt: a terminal window runs the same print mode as plain text."""

    name = 'kimi'
    label = 'Kimi Code'

    def new_session_id(self) -> str:
        return ''  # Kimi picks it: see session_id_from_log

    def prepare(self, job: Job) -> None:
        board_worktree(job)

    def argv(self, job: Job, interactive: bool = False) -> list[str]:
        argv = [*(job.command or command('kimi')), '-p', f'{job.system}\n\n---\n\n{job.prompt}']
        if not interactive:
            argv += ['--output-format', 'stream-json']
        if job.home:
            argv += ['--add-dir', str(job.home)]
        if job.model:
            argv += ['-m', job.model]
        return argv

    @staticmethod
    def events(log: Path) -> list[dict[str, Any]]:
        try:
            lines = log.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                out.append(event)
        return out

    def read(self, log: Path, session_id: str) -> Outcome:
        sid, last, error = session_id, '', ''
        for event in self.events(log):
            if event.get('type') == 'session.resume_hint':
                sid = str(event.get('session_id') or sid)
            elif event.get('type') == 'error':
                error = str(event.get('message') or 'error')
            elif event.get('role') == 'assistant' and isinstance(event.get('content'), str):
                last = event['content'].strip() or last
        return Outcome(last or error or tail(log), None, bool(error) or not last, sid)

    def session_id_from_log(self, log: Path) -> str:
        """Kimi names the session only when it ends."""
        hints = (e for e in self.events(log) if e.get('type') == 'session.resume_hint')
        return next((str(e.get('session_id') or '') for e in hints), '')

    def transcript(self, session_id: str) -> Path | None:
        return None  # a session in a terminal window is followed there

    def last_message(self, run: Run) -> str:
        return ''

    def workdir(self, cwd: str, worktree: str) -> Path | None:
        return None  # the board made the worktree: the session's cwd already is it

    def worktrees_dir(self, cwd: Path) -> Path | None:
        return None

    def resume(self, cwd: str, session_id: str, custom: str = '') -> str:
        if not session_id:
            return ''
        return f'cd {shlex.quote(cwd)} && {shell_join(self.resume_argv(session_id, custom))}'

    def resume_argv(self, session_id: str, custom: str = '') -> list[str]:
        return [*command('kimi', custom), '-S', session_id]


ADAPTERS: dict[str, Adapter] = {'claude': Claude(), 'codex': Codex(), 'kimi': Kimi()}


def adapter(cli: str) -> Adapter:
    return ADAPTERS[cli if cli in ADAPTERS else 'claude']
