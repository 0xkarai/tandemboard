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
    session_id: str
    name: str
    write: bool  # may change files and push
    model: str = ''
    budget_usd: float = 0
    extra_tools: list[str] = field(default_factory=list)
    worktree: str = ''  # name of a fresh git worktree for the session ('' = work in cwd)
    home: Path | None = None  # the board's data directory: the agent writes to it through `tandem`
    settings: dict[str, Any] = field(default_factory=dict)  # Claude Code settings for this run only (hooks)
    command: list[str] = field(default_factory=list)  # how to start the CLI ([] = the default, see `command`)


@dataclass
class Outcome:
    result: str
    cost_usd: float | None
    is_error: bool
    session_id: str = ''


def split_command(text: str) -> list[str]:
    """A command line the human typed (`~/.claude/local/claude`, `npx @openai/codex`) as argv.
    Raises ValueError on unbalanced quotes."""
    if os.name == 'nt':  # keep backslashes in Windows paths, drop the quotes around words
        parts = [p.strip('"') for p in shlex.split(text, posix=False)]
    else:
        parts = shlex.split(text)
    return [os.path.expanduser(parts[0]), *parts[1:]] if parts else []


def command(cli: str, custom: str = '') -> list[str]:
    """How to start an agent CLI: $TANDEM_CLAUDE_BIN / $TANDEM_CODEX_BIN, else the command from the settings
    (`agent.commands`, for a CLI behind an alias or a wrapper), else its usual name on PATH."""
    env = {'claude': 'TANDEM_CLAUDE_BIN', 'codex': 'TANDEM_CODEX_BIN'}[cli]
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


class Claude:
    name = 'claude'
    label = 'Claude Code'
    own_worktree = True  # `--worktree` creates and cleans it up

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
        return argv

    @staticmethod
    def transcript(session_id: str) -> Path | None:
        """Claude Code keeps every session as ~/.claude/projects/<folder>/<session id>.jsonl."""
        if not session_id:
            return None
        root = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects'
        return next(iter(sorted(root.glob(f'*/{session_id}.jsonl'))), None)

    @staticmethod
    def last_message(transcript: Path | None) -> str:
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
    own_worktree = False  # the runner creates a git worktree itself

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
            argv += ['-o', str(self.last_message_file(job))]
        argv += ['-c', 'sandbox_workspace_write.network_access=true']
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

    def resume(self, cwd: str, session_id: str, custom: str = '') -> str:
        if not session_id:
            return ''
        return f'cd {shlex.quote(cwd)} && {shell_join(self.resume_argv(session_id, custom))}'

    def resume_argv(self, session_id: str, custom: str = '') -> list[str]:
        return [*command('codex', custom), 'resume', session_id]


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


def drop_worktree(repo: Path, path: Path) -> None:
    """Remove a throwaway worktree; best effort (a process still in it on Windows keeps its files)."""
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


def make_worktree(repo: Path, root: Path, name: str, branch: bool) -> Path:
    """A fresh git worktree for a Codex session (Claude Code makes its own with `--worktree`)."""
    path = root / 'worktrees' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ['git', 'worktree', 'add', str(path)]
    cmd += ['-b', f'tandem/{name}'] if branch else ['--detach']
    subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=60, check=True)
    return path
