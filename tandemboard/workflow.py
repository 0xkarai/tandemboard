"""Board workflow: configurable columns, what each column means (role), where tasks go next, and agent jobs.

A column is a dict:
    id        stable identifier stored in tasks.status (lowercase, digits, underscore)
    label     custom title; '' means the built-in title for well-known ids
    role      queue | active | review | rework | waiting | done
    next      column a task goes to when the work in this column is finished ('' = none)
    job       agent job started when a task enters the column: '' | work | review | rework | custom
    on_changes  review and custom jobs: column for "changes requested" (custom: optional)
    on_fail   column when the agent gives up, fails or runs out of rounds ('' = stay)
    instructions  custom job only: what the agent does here (a skill like /run-tests, a file path or plain text)
    access    custom job only: read (checks and reports) | write (may change code, commit and push)
    agent     columns with a job: the agent CLI that runs it ('' = the project's or the board's agent; a task's own
              choice still comes first)
"""

import copy
import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tandemboard.i18n import tr
from tandemboard.models import AgentSettings, Column, ColumnLink, Settings
from tandemboard.permissions import GAPS

ROLES = ('queue', 'active', 'review', 'rework', 'waiting', 'done')
JOBS = ('', 'work', 'review', 'rework', 'custom')
JOB_ROLES = {
    'work': {'active'},
    'review': {'review'},
    'rework': {'rework'},
    'custom': {'active', 'review', 'rework'},
}
ACCESS = ('read', 'write')
CLIS = ('claude', 'codex', 'kimi')
CLI_LABELS = {'claude': 'Claude Code', 'codex': 'Codex', 'kimi': 'Kimi Code'}
AGENT_JOBS = ('work', 'review', 'rework', 'custom', 'prioritize')
ID_RE = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
LINKS: tuple[ColumnLink, ...] = ('next', 'on_changes', 'on_fail')  # fields that name another column

DEFAULT_LABELS = {
    'backlog': 'Backlog',
    'todo': 'To do',
    'in_progress': 'In progress',
    'review': 'Review',
    'ai_review': 'AI review',
    'rework': 'Rework',
    'human_review': 'Human review',
    'blocked': 'Blocked',
    'done': 'Done',
}


def needs_human(column: Column) -> bool:
    """Columns where the task itself is a request for human attention, regardless of assignee."""
    return column['role'] == 'waiting' or (column['role'] == 'review' and not column['job'])


def col(cid: str, role: str, next_: str = '', job: str = '', on_changes: str = '', on_fail: str = '') -> Column:
    return {
        'id': cid,
        'label': '',
        'role': role,
        'next': next_,
        'job': job,
        'on_changes': on_changes,
        'on_fail': on_fail,
        'instructions': '',
        'access': '',
        'agent': '',
    }


TEMPLATES: dict[str, list[Column]] = {
    'simple': [
        col('todo', 'queue', 'in_progress'),
        col('in_progress', 'active', 'done'),
        col('done', 'done'),
    ],
    'classic': [
        col('backlog', 'queue', 'todo'),
        col('todo', 'queue', 'in_progress'),
        col('in_progress', 'active', 'review'),
        col('review', 'review', 'done'),
        col('blocked', 'waiting'),
        col('done', 'done'),
    ],
    'ai_review': [
        col('backlog', 'queue', 'todo'),
        col('todo', 'queue', 'in_progress'),
        col('in_progress', 'active', 'ai_review', on_fail='blocked'),
        col('ai_review', 'review', 'human_review', 'review', on_changes='rework', on_fail='blocked'),
        col('rework', 'rework', 'ai_review', 'rework', on_fail='blocked'),
        col('human_review', 'review', 'done'),
        col('blocked', 'waiting'),
        col('done', 'done'),
    ],
}
DEFAULT_TEMPLATE = 'classic'

DEFAULT_SETTINGS: Settings = {
    'onboarded': False,
    'columns': TEMPLATES[DEFAULT_TEMPLATE],
    'features': {
        'prioritize': True,  # "Prioritize" button on queue columns
        'agent_jobs': False,  # master switch: start agent sessions for column jobs
    },
    'agent': {
        'cli': 'claude',
        'model': '',  # '' = the CLI default
        'permission_mode': 'auto',  # for work and rework sessions; review and prioritize are read-only
        'max_parallel': 2,
        'max_rounds': 2,  # review -> rework loops before the task goes to on_fail
        'max_budget_usd': 5.0,  # per session, 0 = no limit
        'work_only_agent_tasks': True,  # the work job skips tasks assigned to the human
        'models': {job: '' for job in AGENT_JOBS},  # per job, '' = agent.model
        'max_turns': 0,  # Claude Code only, 0 = no limit
        'sessions': 'background',  # background: headless; terminal: an interactive session in a terminal window
        'terminal': 'auto',  # auto | terminal | iterm | warp | ghostty | a path to a terminal | a command with {cmd}
        'commands': {cli: '' for cli in CLIS},  # how to start each CLI, '' = its name on PATH (for aliases, wrappers)
        'accepted_gaps': [],  # limits the agent CLI cannot enforce that the human allowed anyway (permissions.GAPS)
    },
}

AGENT_LIMITS = {'max_parallel': (1, 8), 'max_rounds': (0, 10), 'max_budget_usd': (0, 500), 'max_turns': (0, 500)}
PERMISSION_MODES = ('auto', 'acceptEdits', 'dontAsk', 'bypassPermissions')
SESSIONS = ('background', 'terminal')
TERMINALS = ('auto', 'terminal', 'iterm', 'warp', 'ghostty')


def is_terminal_path(value: str) -> bool:
    """A terminal given by its path: an app (`/Applications/kitty.app`) or a program (`~/bin/wezterm`).

    A rooted path (`/usr/bin/kitty`, `\\tools\\wt.exe`) counts on Windows too, as in the web UI (the current drive).
    """
    return value.startswith(('~', '/', '\\')) or Path(value).is_absolute()


def normalize_terminal(value: Any) -> str:
    term = str(value or 'auto').strip()
    if term.lower() in TERMINALS:
        return term.lower()
    if '{cmd}' not in term and not is_terminal_path(term):
        raise ValueError(
            tr(
                'terminal must be one of {values}, a path to a terminal, or a command with {{cmd}}',
                values=', '.join(TERMINALS),
            )
        )
    return term


def deep_merge(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(copy.deepcopy(base))
    for k, v in patch.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def normalize_columns(raw: Sequence[Mapping[str, Any]]) -> list[Column]:
    """Validates a column list; raises ValueError with a readable message."""
    if not raw:
        raise ValueError(tr('the board needs at least one column'))
    cols = []
    for item in raw:
        c = col(str(item.get('id', '')).strip(), str(item.get('role', '')).strip())
        c['label'] = ' '.join(str(item.get('label') or '').split())[:40]
        c['job'] = str(item.get('job') or '').strip()
        c['access'] = str(item.get('access') or '').strip()
        for key in LINKS:
            c[key] = str(item.get(key) or '').strip()
        c['instructions'] = str(item.get('instructions') or '').strip()[:4000]
        c['agent'] = str(item.get('agent') or '').strip()
        cols.append(c)
    ids = [c['id'] for c in cols]
    for c in cols:
        if not ID_RE.match(c['id']):
            raise ValueError(tr('bad column id {id!r}: use lowercase letters, digits and _', id=c['id']))
        if c['role'] not in ROLES:
            raise ValueError(tr('column {id}: role must be one of {values}', id=c['id'], values=', '.join(ROLES)))
        if c['job'] not in JOBS:
            raise ValueError(
                tr('column {id}: job must be one of {values}', id=c['id'], values=', '.join(j for j in JOBS if j))
            )
        if c['job'] and c['role'] not in JOB_ROLES[c['job']]:
            raise ValueError(
                tr(
                    'column {id}: the {job} job needs a column with the {role} role',
                    id=c['id'],
                    job=c['job'],
                    role='/'.join(JOB_ROLES[c['job']]),
                )
            )
        if c['job'] == 'custom':
            if not c['instructions']:
                raise ValueError(tr('column {id}: a custom agent step needs instructions', id=c['id']))
            c['access'] = c['access'] or 'read'
            if c['access'] not in ACCESS:
                raise ValueError(tr('column {id}: access must be read or write', id=c['id']))
        else:
            c['instructions'], c['access'] = '', ''
        if c['job'] not in ('review', 'custom'):
            c['on_changes'] = ''
        if c['agent'] not in ('', *CLIS):
            raise ValueError(tr('column {id}: agent must be one of {values}', id=c['id'], values=', '.join(CLIS)))
        if not c['job']:
            c['agent'] = ''  # nothing runs here
        for key in LINKS:
            if c[key] and c[key] not in ids:
                raise ValueError(
                    tr('column {id}: {key} points to unknown column {target!r}', id=c['id'], key=key, target=c[key])
                )
            if c[key] == c['id']:
                raise ValueError(tr('column {id}: {key} cannot point to itself', id=c['id'], key=key))
        if c['job'] == 'review' and not c['on_changes']:
            raise ValueError(tr('column {id}: a review job needs a column for requested changes', id=c['id']))
    done = {c['id'] for c in cols if c['role'] == 'done'}
    for c in cols:
        for key in ('next', 'on_changes'):
            if c['job'] and c[key] in done:
                raise ValueError(
                    tr(
                        'column {id}: only the human closes a task, an agent step cannot lead to {target}',
                        id=c['id'],
                        target=c[key],
                    )
                )
    if len(set(ids)) != len(ids):
        raise ValueError(tr('column ids must be unique'))
    if not any(c['role'] == 'done' for c in cols):
        raise ValueError(tr('the board needs a column with the done role'))
    if not any(c['role'] == 'queue' for c in cols):
        raise ValueError(tr('the board needs a column with the queue role'))
    return cols


def normalize_agent(raw: Mapping[str, Any]) -> AgentSettings:
    agent = deep_merge(DEFAULT_SETTINGS['agent'], raw)
    if agent['cli'] not in CLIS:
        raise ValueError(tr('cli must be one of {values}', values=', '.join(CLIS)))
    agent['models'] = {job: str(agent['models'].get(job) or '').strip() for job in AGENT_JOBS}
    if agent['permission_mode'] not in PERMISSION_MODES:
        raise ValueError(tr('permission_mode must be one of {values}', values=', '.join(PERMISSION_MODES)))
    agent['model'] = str(agent['model'] or '').strip()
    for key, (lo, hi) in AGENT_LIMITS.items():
        value = float(agent[key])
        if not lo <= value <= hi:
            raise ValueError(tr('{key} must be between {lo} and {hi}', key=key, lo=lo, hi=hi))
        agent[key] = value if key == 'max_budget_usd' else int(value)
    agent['work_only_agent_tasks'] = bool(agent['work_only_agent_tasks'])
    if agent['sessions'] not in SESSIONS:
        raise ValueError(tr('sessions must be one of {values}', values=', '.join(SESSIONS)))
    agent['terminal'] = normalize_terminal(agent['terminal'])
    gaps = agent['accepted_gaps'] if isinstance(agent['accepted_gaps'], list) else []
    agent['accepted_gaps'] = sorted({str(g) for g in gaps if str(g) in GAPS})
    commands = agent['commands'] if isinstance(agent['commands'], dict) else {}
    agent['commands'] = {cli: str(commands.get(cli) or '').strip()[:500] for cli in CLIS}
    for cli, cmd in agent['commands'].items():
        try:
            shlex.split(cmd)
        except ValueError:
            raise ValueError(tr('{cli} command: unbalanced quotes in {cmd!r}', cli=cli, cmd=cmd)) from None
    return cast(AgentSettings, agent)


MODES = ('simple', 'review', 'ai')


def preset(mode: str, review: bool = True, rework: bool = True, work: bool = False) -> list[Column]:
    """Columns for the simple setup questions: how the human works and what agents should do."""
    if mode not in MODES:
        raise ValueError(tr('mode must be one of {values}', values=', '.join(MODES)))
    if mode == 'simple':
        cols = copy.deepcopy(TEMPLATES['simple'])
    elif mode == 'review' or not review:
        cols = copy.deepcopy(TEMPLATES['classic'])
    else:
        cols = copy.deepcopy(TEMPLATES['ai_review'])
        if not rework:
            next(c for c in cols if c['id'] == 'rework')['job'] = ''
    if work:
        active = next(c for c in cols if c['role'] == 'active')
        active['job'] = 'work'
        if active['next'] in {c['id'] for c in cols if c['role'] == 'done'}:  # only the human closes a task
            cols.insert(cols.index(active) + 1, col('review', 'review', active['next']))
            active['next'] = 'review'
        active['on_fail'] = active['on_fail'] or next((c['id'] for c in cols if c['role'] == 'waiting'), '')
    return cols


def auto_moves(old: list[Column], new: list[Column], fallback: str) -> dict[str, str]:
    """Where tasks of removed columns go: a new column with the same role, else the fallback."""
    new_ids = {c['id'] for c in new}
    moves = {}
    for c in old:
        if c['id'] in new_ids:
            continue
        same = next((n['id'] for n in new if n['role'] == c['role']), None)
        moves[c['id']] = same or fallback
    return moves
