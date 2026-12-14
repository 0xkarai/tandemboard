"""Task context for agents: one compact brief with everything the board knows about a task.

The brief goes into the prompt of every session the board starts, and `tandem context ID` prints it for sessions
the human starts. It saves the agent a round of `tandem show`, `tandem epic show` and `tandem runs` calls, and it
carries what earlier sessions found (the reviewer's verdict reaches the rework session, the rework answer reaches the
next review).
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from tandemboard.db import Board, NotFoundError
from tandemboard.models import Task

MAX_COMMENTS = 8
MAX_RUNS = 3
CUT = 700  # characters per comment, note or run result
CUT_LONG = 2500  # description and notes


def cut(text: str, limit: int) -> str:
    text = (text or '').strip()
    return text if len(text) <= limit else text[:limit].rstrip() + ' […]'


def quote(text: str) -> str:
    return '\n'.join('> ' + line if line else '>' for line in text.splitlines())


def history(board: Board, events: list[dict[str, Any]], project: str | None = None) -> list[str]:
    """Comments and status notes, newest last; only what was said, not every edit."""
    out = []
    for e in events:
        when = e['created_at'][:16].replace('T', ' ')
        who = e['author'] if e['actor'] == 'agent' else f'{e["author"]} (human)'
        if e['kind'] == 'comment' and e['body'].strip():
            out.append(f'- {when} {who}:\n{quote(cut(e["body"], CUT))}')
        elif e['kind'] == 'status':
            to = board.status_label(e['data'].get('to', ''), project) if e['data'].get('to') else '?'
            verdict = e['data'].get('verdict')
            head = f'- {when} {who} moved it to "{to}"' + (f' (review verdict: {verdict})' if verdict else '')
            out.append(head + (f':\n{quote(cut(e["body"], CUT))}' if e['body'].strip() else ''))
    return out[-MAX_COMMENTS:]


def task_brief(board: Board, task_id: int) -> str:
    detail = board.detail(task_id)
    task = detail['task']
    alias = f' (#{task["id"]})' if task['ref'] != f'#{task["id"]}' else ''
    lines = [f'## Task {task["ref"]}{alias}: {task["title"]}', '']
    facts = [
        f'status: {board.status_label(task["status"], task["project"])} ({task["status"]})',
        f'assignee: {task["assignee"] or "nobody"}',
    ]
    if task['project']:
        facts.append(f'project: {task["project"]}' + (f' / {task["component"]}' if task['component'] else ''))
    if task['tags']:
        facts.append('badges: ' + ', '.join(task['tags']))
    if task['mr_url']:
        facts.append(f'merge request: {task["mr_url"]}')
    if task['rank_note']:
        facts.append(f'why it is at this place in the queue: {task["rank_note"]}')
    lines += [f'- {f}' for f in facts]
    if task['description'].strip():
        lines += ['', '### Description', cut(task['description'], CUT_LONG)]
    if task['notes'].strip():
        lines += ['', '### Notes (technical, for agents)', cut(task['notes'], CUT_LONG)]

    if task['epic_id']:
        try:
            epic = board.epic_detail(task['epic_id'])
        except NotFoundError:
            epic = None
        if epic:
            lines += ['', f'### Epic {epic["epic"]["ref"]}: {epic["epic"]["title"]}']
            if epic['epic']['description'].strip():
                lines.append(cut(epic['epic']['description'], CUT))
            done = board.done_statuses(task['project'])
            others = [t for t in epic['tasks'] if t['id'] != task['id'] and t['status'] not in done]
            if others:
                lines.append('Other open tasks of the epic (do not do their work here):')
                lines += [
                    f'- {t["ref"]} {t["title"]} [{board.status_label(t["status"], task["project"])}]'
                    for t in others[:12]
                ]

    said = history(board, detail['events'], task['project'])
    if said:
        lines += ['', '### Recent comments and moves', *said]

    runs = [r for r in board.list_runs(task_id=task_id, limit=20) if r['status'] in ('done', 'failed', 'interrupted')]
    if runs:
        lines += ['', '### Earlier agent sessions on this task']
        for r in runs[:MAX_RUNS]:
            lines.append(f'- {r["kind"]}, {r["status"]}, {r["created_at"][:16].replace("T", " ")}:')
            if r['result']:
                lines.append(quote(cut(r['result'], CUT)))

    if detail['artifacts']:
        lines += ['', '### Attachments']
        for a in detail['artifacts']:
            if a['kind'] == 'link':
                lines.append(f'- {a["name"] or a["url"]}: {a["url"]}')
            else:
                path = artifact_path(board, a['id'])
                lines.append(f'- {a["name"]} ({a["kind"]}): `{path}`' if path else f'- {a["name"]} ({a["kind"]})')
    return '\n'.join(lines).strip() + '\n'


def artifact_path(board: Board, artifact_id: int) -> Path | None:
    try:
        path = board.artifact_path(board.artifact(artifact_id))
    except (NotFoundError, ValueError, KeyError, TypeError):
        return None
    return path if path.is_file() else None


def board_digest(board: Board, project: str, limit: int = 6) -> str:
    """A few lines about the project for an interactive session: what is in progress and what waits for whom."""
    tasks = [t for t in board.list_tasks(project=project) if not t['hidden']]
    if not tasks:
        return ''
    roles = {c['id']: c['role'] for c in board.columns(project)}

    def pick(pred: Callable[[Task], bool]) -> list[Task]:
        return [t for t in tasks if pred(t)][:limit]

    groups = [
        ('In progress', pick(lambda t: roles.get(t['status']) == 'active')),
        (
            'Assigned to the agent, not started',
            pick(lambda t: t['assignee'] == 'agent' and roles.get(t['status']) == 'queue'),
        ),
        (
            'Waiting for the human',
            pick(lambda t: roles.get(t['status']) in ('waiting', 'review') and t['assignee'] == 'human'),
        ),
    ]
    lines = [f'Tandem board, project "{project}" (`tandem ls` for the full list, `tandem context N` for a task brief):']
    for title, items in groups:
        if items:
            lines.append(f'{title}: ' + '; '.join(f'{t["ref"]} {t["title"]}' for t in items))
    return '\n'.join(lines) if len(lines) > 1 else ''
