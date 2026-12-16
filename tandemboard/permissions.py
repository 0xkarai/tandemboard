"""What a board session may read, change and send, said before it starts, and the limits that cannot be enforced.

`profile()` describes one job (work, review, rework, a custom step, prioritization) for an agent CLI and the place it
runs in: the web board shows it in Settings and `tandem permissions` prints it. `gaps()` lists the limits the agent
CLI cannot enforce for a job that should not push or merge; the runner starts such a session only after the human
allowed it (`agent.accepted_gaps`) or removed the gap (a reviewer token, another agent).

Messages are plain English: the CLI translates them with `tr()`, the web board with its own dictionary.
"""

import os
from collections.abc import Iterable, Mapping
from typing import Any

# A token with read and comment rights only, used by sessions that must not push or merge instead of the human's
# own gh/glab login: the variable of the `tandem serve` process -> the variable gh/glab read.
REVIEW_TOKENS = {'TANDEM_REVIEW_GH_TOKEN': 'GH_TOKEN', 'TANDEM_REVIEW_GITLAB_TOKEN': 'GITLAB_TOKEN'}

CODEX_FORGE = 'codex_forge'
KIMI_UNLIMITED = 'kimi_unlimited'
GAPS = {
    CODEX_FORGE: (
        'Codex cannot limit which commands a session runs: with your gh/glab login a session that should only read '
        'and comment could push, approve or merge. Give reviewers a token with comment rights only (TANDEM_REVIEW_GH_TOKEN or '
        'TANDEM_REVIEW_GITLAB_TOKEN), choose Claude Code for this project, or allow it anyway.'
    ),
    KIMI_UNLIMITED: (
        'Kimi Code has no sandbox and no command rules in print mode: a session that should only read and comment '
        'could change files, commit, push, approve or merge. A reviewer token limits gh/glab only. Choose Claude Code '
        'for this job, or allow it anyway.'
    ),
}

READ_ONLY_KINDS = ('review', 'prioritize')

WHERE_BACKGROUND = 'In the background: you see the log and can watch it live.'
WHERE_TERMINAL = 'In a terminal window: you watch it and answer its questions.'
WHERE_WORKTREE = 'In a new git worktree of the project folder, not in your checkout.'
WHERE_PROJECT = 'In the project folder, as it is checked out now.'
WHERE_COPY = 'In a throwaway copy of the project (a git worktree in the board folder), removed when it ends.'

READ_FILES = 'Files of the project, and other files your user can read: the agent CLI does not limit reading.'
READ_BOARD = 'The board: tasks, comments and notes, through tandem.'

CHANGE_WORKTREE = 'Any file in its worktree; commits to its branch.'
CHANGE_RULES = 'Only its rules file in .tandem/ of the project folder; no code.'
CHANGE_CHECKS = 'No files: edits are denied. Tests and linters it runs may still write their own output.'
CHANGE_COPY = 'Files in its throwaway copy only: your checkout and the branch stay as they are, it cannot commit.'
CHANGE_NONE = 'No files.'
CHANGE_BOARD = 'The board through tandem: comments, notes, moves and verdicts.'

RUN_AUTO = 'Commands outside the allowed list pass a safety check that stops risky ones.'
RUN_LIST = 'Commands: only the allowed list; the rest is denied.'
RUN_BYPASS = 'Any command, without checks.'
RUN_ASK = 'Commands outside the allowed list: it asks you first.'
RUN_READING = 'Commands: reading ones (git diff, git log, grep…), gh and glab; the rest is denied.'
RUN_TANDEM = 'Commands: only tandem.'
RUN_CODEX = 'Any command inside the Codex sandbox: it writes only to its folder and the board folder.'
RUN_KIMI = 'Any command, without checks: Kimi Code has no sandbox or command rules in print mode.'
CHANGE_KIMI = 'Any file your user can write: it starts in a throwaway copy, but nothing keeps it there.'

SEND_PUSH = 'Pushes and merge requests, with your gh/glab login.'
SEND_COMMENTS = 'Review comments and replies in the merge request, with your gh/glab login.'
SEND_COMMENTS_TOKEN = 'Review comments and replies in the merge request, with the reviewer token.'
SEND_NOTHING = 'Nothing outside the board.'

DENY_MERGE = 'Merging: gh pr merge, glab mr merge and merge API calls are denied.'
DENY_PUSH = 'Commits, pushes, approving or closing the merge request: these commands are denied.'

WARN_PATTERNS = (
    'gh and glab use your login. Denied commands are matched by their text, so an unusual API call could slip '
    'through; a reviewer token with comment rights only closes that.'
)
WARN_CODEX_MERGE = 'Codex cannot deny commands: only the instructions keep it from merging.'
WARN_CODEX_BOARD = 'Codex may write the board folder directly, not only through tandem: it needs that for tandem.'
WARN_KIMI = 'Kimi Code cannot deny commands: only the instructions keep it from pushing or merging.'
WARN_BYPASS = 'bypassPermissions: no checks at all, the agent can run anything on your computer.'
WARN_EXTRA_TOOLS = 'The project allows extra tools; denied commands stay denied.'
WARN_TOKEN_GITHUB = 'The reviewer token covers GitHub only: glab still uses your login.'
WARN_TOKEN_GITLAB = 'The reviewer token covers GitLab only: gh still uses your login.'


JOB_TITLES = {
    'work': 'Implementation',
    'review': 'AI review',
    'rework': 'Rework',
    'custom:read': 'Custom step that only checks',
    'custom:write': 'Custom step that changes code',
    'prioritize': 'Prioritization',
}
SECTIONS = (
    ('where', 'Where'),
    ('read', 'Reads'),
    ('change', 'Changes'),
    ('run', 'Runs'),
    ('send', 'Sends'),
    ('denied', 'Cannot'),
)


def title(item: dict[str, Any]) -> str:
    return JOB_TITLES[f'custom:{item["access"]}' if item['kind'] == 'custom' else item['kind']]


def review_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """GH_TOKEN / GITLAB_TOKEN for a session that must not push or merge, when the human gave a reviewer token."""
    env = os.environ if environ is None else environ
    return {dst: env[src] for src, dst in REVIEW_TOKENS.items() if env.get(src)}


def is_read_only(kind: str, access: str = '') -> bool:
    """Jobs that must not change the code, push or merge: review, prioritization, a custom step that only checks."""
    return kind in READ_ONLY_KINDS or (kind == 'custom' and access != 'write')


def gaps(cli: str, kind: str, access: str = '', environ: Mapping[str, str] | None = None) -> list[str]:
    """Limits the agent CLI cannot enforce for this job (ids of GAPS)."""
    if cli == 'codex' and is_read_only(kind, access) and not review_env(environ):
        return [CODEX_FORGE]
    if cli == 'kimi' and is_read_only(kind, access):
        return [KIMI_UNLIMITED]
    return []


def blocking(found: Iterable[str], accepted: Iterable[str]) -> list[str]:
    """Gaps the human has not allowed yet: the session waits for their decision."""
    ok = set(accepted)
    return [g for g in found if g not in ok]


def claude_commands(mode: str, interactive: bool) -> str:
    """How Claude Code treats commands outside the allowed list in a permission mode (see `Claude.argv`)."""
    if mode == 'auto':
        return RUN_AUTO
    if mode == 'bypassPermissions':
        return RUN_BYPASS
    return RUN_ASK if interactive else RUN_LIST


def profile(
    cli: str,
    kind: str,
    access: str = '',
    sessions: str = 'background',
    permission_mode: str = 'auto',
    extra_tools: Iterable[str] = (),
    environ: Mapping[str, str] | None = None,
    accepted: Iterable[str] = (),
) -> dict[str, Any]:
    """Who runs a job, where, and what it can read, change and send. Mirrors `agents.Claude/Codex/Kimi.argv`."""
    read_only = is_read_only(kind, access)
    interactive = sessions == 'terminal' and kind != 'prioritize'  # prioritization always runs in the background
    tokens = review_env(environ) if read_only else {}
    claude = cli not in ('codex', 'kimi')
    kimi = cli == 'kimi'
    where = [WHERE_TERMINAL if interactive else WHERE_BACKGROUND]
    change: list[str] = []
    run: list[str] = []
    send: list[str] = []
    denied: list[str] = []
    warnings: list[str] = []
    if not read_only:
        where.append(WHERE_WORKTREE)
        change.append(CHANGE_WORKTREE)
        send.append(SEND_PUSH)
        if claude:
            run.append(claude_commands(permission_mode, interactive))
            if permission_mode == 'bypassPermissions':
                warnings.append(WARN_BYPASS)
    elif claude:
        where.append(WHERE_PROJECT)
        if kind == 'review':
            change.append(CHANGE_RULES)
            run.append(RUN_ASK if interactive else RUN_READING)
        elif kind == 'custom':
            change.append(CHANGE_CHECKS)
            run.append(claude_commands(permission_mode, interactive))
            if permission_mode == 'bypassPermissions':
                warnings.append(WARN_BYPASS)
        else:
            change.append(CHANGE_NONE)
            run.append(RUN_TANDEM)
    else:
        where.append(WHERE_COPY)
        change.append(CHANGE_KIMI if kimi else CHANGE_COPY)
    if not claude:
        run.append(RUN_KIMI if kimi else RUN_CODEX)
    change.append(CHANGE_BOARD)
    if read_only:
        if claude and kind == 'prioritize':
            send.append(SEND_NOTHING)
        else:
            send.append(SEND_COMMENTS_TOKEN if tokens else SEND_COMMENTS)
    if claude:
        denied.append(DENY_MERGE)
        if read_only:
            denied.append(DENY_PUSH)
        if read_only and kind != 'prioritize' and not tokens:
            warnings.append(WARN_PATTERNS)
        if list(extra_tools) and kind != 'prioritize':
            warnings.append(WARN_EXTRA_TOOLS)
    elif kimi:
        warnings.append(WARN_KIMI)
    else:
        warnings.append(WARN_CODEX_BOARD)
        if not read_only:
            warnings.append(WARN_CODEX_MERGE)
    if len(tokens) == 1:
        warnings.append(WARN_TOKEN_GITHUB if 'GH_TOKEN' in tokens else WARN_TOKEN_GITLAB)
    found = gaps(cli, kind, access, environ)
    return {
        'cli': cli if cli in ('codex', 'kimi') else 'claude',
        'kind': kind,
        'access': 'read' if read_only else 'write',
        'where': where,
        'read': [READ_FILES, READ_BOARD],
        'change': change,
        'run': run,
        'send': send,
        'denied': denied,
        'warnings': warnings,
        'gaps': [{'id': g, 'text': GAPS[g], 'accepted': g in set(accepted)} for g in found],
    }


def board_jobs(columns: Iterable[Mapping[str, Any]], prioritize: bool) -> list[tuple[str, str]]:
    """(job, access) pairs the columns start, in column order, each once; prioritization last."""
    out: list[tuple[str, str]] = []
    for c in columns:
        if c.get('job'):
            item = (c['job'], (c.get('access') or 'read') if c['job'] == 'custom' else '')
            if item not in out:
                out.append(item)
    if prioritize:
        out.append(('prioritize', ''))
    return out


def project_profiles(
    settings: Mapping[str, Any],
    project: Mapping[str, Any] | None,
    columns: Iterable[Mapping[str, Any]],
    environ: Mapping[str, str] | None = None,
    task_clis: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Profiles of every job the board would start for a project (or the board, `project=None`).

    A column that names its own agent runs its job there. `task_clis` are the agents single tasks picked
    (`tandem edit N --agent`): their task jobs are listed too, so a limit only that agent has (a Codex reviewer in a
    Claude project) shows up with its "Allow anyway" choice.
    """
    agent = settings['agent']
    project = project or {}
    cli = project.get('cli') or agent['cli']
    sessions = project.get('sessions') or agent['sessions']
    columns = list(columns)
    wanted: list[tuple[str, str, str]] = []
    for c in columns:
        if c.get('job'):
            item = (c.get('agent') or cli, c['job'], (c.get('access') or 'read') if c['job'] == 'custom' else '')
            if item not in wanted:
                wanted.append(item)
    if settings['features']['prioritize']:
        wanted.append((cli, 'prioritize', ''))
    jobs = board_jobs(columns, prioritize=False)
    for other in sorted({c for c in task_clis if c}):  # no task in a prioritization
        wanted += [(other, kind, access) for kind, access in jobs if (other, kind, access) not in wanted]
    return [
        profile(
            c,
            kind,
            access,
            sessions,
            agent['permission_mode'],
            project.get('allowed_tools') or (),
            environ,
            agent.get('accepted_gaps') or (),
        )
        for c, kind, access in wanted
    ]
