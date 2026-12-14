"""The `tandem` CLI: the AI agent's interface to the board. Acts as the agent by default (actor=agent).

The agent's name comes from TANDEM_AUTHOR or is detected from the environment. To act as the human:
`tandem --as human ...`.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from importlib import resources
from pathlib import Path
from typing import Any

import uvicorn

from tandemboard import __version__
from tandemboard.cli_agents import COMMANDS as AGENT_COMMANDS
from tandemboard.cli_agents import (
    EpicRef,
    add_parsers,
    add_project_parsers,
    resolve_refs,
    run_agents,
    run_project_config,
    task_ref,
)
from tandemboard.config import agent_name, base_url, human_name, port
from tandemboard.db import EPIC_STATUS_LABELS, Board, NotFoundError
from tandemboard.i18n import lang, tr
from tandemboard.runner import LOG_FILE

ALIASES = {
    'wip': 'in_progress',
    'progress': 'in_progress',
    'doing': 'in_progress',
    'in-progress': 'in_progress',
    'inprogress': 'in_progress',
    'start': 'in_progress',
    'closed': 'done',
    'finished': 'done',
    'block': 'blocked',
}


def norm_status(raw: str, board: Board) -> str:
    key = raw.strip().lower().replace(' ', '_')
    statuses = board.statuses()
    if key not in statuses and key != 'next':
        key = ALIASES.get(key, key)
    if key not in statuses and key != 'next':
        allowed = ', '.join([*statuses, 'next'])
        raise SystemExit(tr('unknown status {status!r}; allowed: {allowed}', status=raw, allowed=allowed))
    return key


def busy_summary(counts: dict[str, int], board: Board, project: str | None = None) -> str:
    """'in progress 1, review 2, blocked 1' over the project's columns where work is happening or waiting."""
    roles = {'active', 'review', 'rework', 'waiting'}
    return ', '.join(
        f'{board.status_label(c["id"], project).lower()} {counts[c["id"]]}'
        for c in board.columns(project)
        if c['role'] in roles and counts.get(c['id'])
    )


def epic_id(raw: str) -> int | EpicRef:
    """E-3, E3, e3, 3 -> 3; none/0/'' -> 0 (no epic); TAN-E3 -> the epic number inside a project."""
    if re.fullmatch(r'(?i)[^\W_]\w*-e\d+', raw.strip()):
        return EpicRef(raw.strip())
    key = raw.strip().lower().removeprefix('e').lstrip('-')
    if key in {'', 'none', 'no', '0'}:
        return 0
    if not key.isdigit():
        raise argparse.ArgumentTypeError(tr('not an epic number: {raw!r} (expected TAN-E3, E-3 or 3)', raw=raw))
    return int(key)


def epic_label(epics: dict[int, str], eid: int | None) -> str:
    return f' {{{epics.get(eid, "?")}}}' if eid else ''


def read_text(value: str) -> str:
    return sys.stdin.read() if value == '-' else value


ALL_PROJECTS = {'all', '*'}


def git_root() -> Path | None:
    """Root of the main repository for the current directory (a worktree resolves to its main repository)."""
    try:
        res = subprocess.run(
            ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    common = Path(res.stdout.strip())
    return common.parent if common.name == '.git' else common


def detect(board: Board) -> dict[str, str]:
    """Project and component of the current directory, and where they came from: env, a linked directory, git."""
    if env := os.environ.get('TANDEM_PROJECT'):
        return {'project': env, 'component': os.environ.get('TANDEM_COMPONENT', ''), 'source': 'TANDEM_PROJECT'}
    root = git_root()
    candidates = [Path.cwd().resolve()] + ([root.resolve()] if root else [])
    if link := board.project_for_paths(candidates):
        source = tr('linked directory {path}', path=link['path'])
        return {'project': link['project'], 'component': link['component'], 'source': source}
    if root:
        return {'project': root.name, 'component': '', 'source': tr('git repository {path}', path=root)}
    return {'project': '', 'component': '', 'source': ''}


def default_project(board: Board) -> str:
    return detect(board)['project']


def where_label(t: dict[str, Any]) -> str:
    """[project/component] for lists."""
    name = '/'.join(x for x in (t['project'], t.get('component', '')) if x)
    return f' [{name}]' if name else ''


def project_scope(board: Board, raw: str | None) -> str | None:
    """-p value -> project filter: None = every project. Without -p: the current project, if any."""
    if raw is None or raw == '.':
        return default_project(board) or None
    return None if raw.strip().lower() in ALL_PROJECTS else raw.strip()


def short_time(iso: str) -> str:
    return iso.replace('T', ' ')[:16]


def mr_label(url: str) -> str:
    """https://git…/merge_requests/42 -> !42, …/pull/12 -> PR #12."""
    if m := re.search(r'/merge_requests/(\d+)', url):
        return f'!{m[1]}'
    if m := re.search(r'/pull/(\d+)', url):
        return f'PR #{m[1]}'
    return 'MR'


def mr_arg(raw: str) -> str:
    return '' if raw.strip().lower() in {'', 'none', '-'} else raw.strip()


def describe_event(e: dict[str, Any]) -> str:
    who = f'{e["author"]}({e["actor"]})'
    data = e['data']
    match e['kind']:
        case 'created':
            head = tr('task created')
        case 'status':
            head = tr('status {old} → {new}', old=data.get('from'), new=data.get('to'))
        case 'comment':
            head = tr('comment')
        case 'artifact':
            head = tr('artifact @{id} {name}', id=data.get('artifact_id'), name=data.get('name'))
        case 'edit':
            fields = data.get('fields', [])
            head = tr('edited: {fields}', fields=', '.join('MR' if f == 'mr_url' else f for f in fields))
            if 'tags' in fields:
                parts = [f'+{x}' for x in data.get('tags_added', [])] + [f'−{x}' for x in data.get('tags_removed', [])]
                head = tr('badges: {changes}', changes=' '.join(parts))
            if 'epic_id' in data:
                head += f' → E-{data["epic_id"]}' if data['epic_id'] else ' → ' + tr('no epic')
            if 'hidden' in data:
                head = tr('hidden from the board') if data['hidden'] else tr('shown on the board')
            if 'mr_url' in data:
                head += f' → {mr_label(data["mr_url"])} {data["mr_url"]}' if data['mr_url'] else ' → ' + tr('unlinked')
        case _:
            head = e['kind']
    line = f'  {short_time(e["created_at"])}  {who}: {head}'
    if e['body']:
        line += '\n' + '\n'.join('      ' + ln for ln in e['body'].rstrip().splitlines())
    return line


def print_block(title: str, text: str) -> None:
    if text.strip():
        print(f'\n{title}:')
        print('\n'.join('  ' + ln for ln in text.splitlines()))


def merged_notes(current: str, replace: str | None, append: str | None) -> str | None:
    """--notes replaces the notes field, --notes-add appends to it."""
    if replace is None and append is None:
        return None
    base = read_text(replace) if replace is not None else current
    if append is not None:
        base = (base.rstrip() + '\n' if base.strip() else '') + read_text(append)
    return base


def print_task(d: dict[str, Any], board: Board) -> None:
    t = d['task']
    alias = f' (#{t["id"]})' if t['ref'] != f'#{t["id"]}' else ''
    print(f'{t["ref"]}{alias} [{t["status"]}] {t["title"]}')
    ep = board.get_epic(t['epic_id']) if t['epic_id'] else None
    epic = f'{ep["ref"]} {ep["title"]}' if ep else '—'
    meta = [
        tr('epic: {v}', v=epic),
        tr('project: {v}', v=where_label(t).strip(' []') or '—'),
        tr('assignee: {v}', v=t['assignee'] or '—'),
        tr('badges: {changes}', changes=', '.join(t['tags']) or '—'),
        tr('on board: no (hidden)') if t.get('hidden') else tr('on board: yes'),
        tr('updated: {v}', v=short_time(t['updated_at'])),
    ]
    print('  ' + ' · '.join(meta))
    print(f'  {base_url()}/#{t["id"]}')
    if t.get('mr_url'):
        print(f'  MR {mr_label(t["mr_url"])}: {t["mr_url"]}')
    print_block(tr('Description'), t['description'])
    print_block(tr('Notes (for the agent)'), t.get('notes') or '')
    if d['artifacts']:
        print('\n' + tr('Artifacts') + ':')
        for a in d['artifacts']:
            extra = f' → {a["url"]}' if a['kind'] == 'link' else ''
            print(f'  @{a["id"]} [{a["kind"]}] {a["name"]}{extra}')
    print('\n' + tr('History') + ':')
    for e in d['events']:
        print(describe_event(e))


def print_list(tasks: list[dict[str, Any]], board: Board, epics: dict[int, str] | None = None) -> None:
    if not tasks:
        print(tr('no tasks'))
        return
    projects = {t['project'] for t in tasks}
    project = next(iter(projects)) if len(projects) == 1 else None  # one project: its own columns and titles
    for st in board.statuses(project):
        group = [t for t in tasks if t['status'] == st]
        if not group:
            continue
        print(f'{board.status_label(st, project)} ({st})')
        for t in group:
            proj = where_label(t)
            extra = f' @{t["assignee"]}' if t['assignee'] else ''
            extra += f' MR {mr_label(t["mr_url"])}' if t.get('mr_url') else ''
            extra += ''.join(f' <{x}>' for x in t.get('tags', []))
            extra += ' [' + tr('hidden from the board') + ']' if t.get('hidden') else ''
            label = epic_label(epics, t['epic_id']) if epics is not None else ''
            print(f'  {t["ref"]:<7} {t["title"]}{proj}{extra}{label}')


def print_epic(d: dict[str, Any], board: Board) -> None:
    e = d['epic']
    print(f'{e["ref"]} [{e["status"]}] {e["title"]}')
    print(
        '  '
        + tr('project: {v}', v=e['project'] or '—')
        + ' · '
        + tr('done {done}/{total}', done=e['done'], total=e['total'])
        + f' · {base_url()}/#E{e["id"]}'
    )
    print('  ' + tr('badges: {changes}', changes=', '.join(e['tags']) or '—'))
    hidden = sum(1 for t in d['tasks'] if t.get('hidden'))
    if e.get('tasks_hidden') or hidden:
        state = tr('new tasks are created hidden') if e.get('tasks_hidden') else tr('new tasks are visible')
        print(
            '  '
            + tr('hidden from the board: {n} of {total}; {state}. Show all:', n=hidden, total=e['total'], state=state)
            + f' tandem epic publish {e["ref"]}'
        )
    print_block(tr('Description'), e['description'])
    print_block(tr('Notes (for the agent)'), e.get('notes') or '')
    print('\n' + tr('Tasks') + ':')
    print_list(d['tasks'], board)


def print_guide() -> None:
    name = 'guide.ru.md' if lang() == 'ru' else 'guide.md'
    sys.stdout.write(resources.files('tandemboard').joinpath(name).read_text(encoding='utf-8'))


def add_ids(s: argparse.ArgumentParser, kind: Any = task_ref) -> None:
    s.add_argument('ids', type=kind, nargs='+')
    s.add_argument('-a', '--add', action='append', default=[], help=tr('add a badge'))
    s.add_argument('-r', '--rm', action='append', default=[], help=tr('remove a badge'))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='tandem', description=tr('Task board shared by a human and an AI agent'))
    p.add_argument('--version', action='version', version=f'tandemboard {__version__}')
    p.add_argument(
        '--as', dest='actor', choices=['agent', 'human'], default='agent', help=tr('who performs the action')
    )
    sub = p.add_subparsers(dest='cmd', required=True)
    stdin = tr('"-" reads stdin')

    s = sub.add_parser('ls', help=tr('list tasks'))
    s.add_argument('-s', '--status')
    s.add_argument('-p', '--project', help=tr('project (default: the current one; "all" = every project)'))
    s.add_argument('-a', '--all', action='store_true', help=tr('include done'))
    s.add_argument('--mine', action='store_true', help=tr('only tasks assigned to the agent'))
    s.add_argument('-e', '--epic', type=epic_id, help=tr('only tasks of the epic (none = without an epic)'))
    s.add_argument('-t', '--tag', help=tr('only tasks with the badge'))
    s.add_argument('-c', '--component', help=tr('only tasks of the component (backend, frontend, …)'))
    s.add_argument('--json', action='store_true')

    s = sub.add_parser('show', help=tr('the whole task: description, notes, artifacts, history'))
    s.add_argument('id', type=task_ref)
    s.add_argument('--json', action='store_true')

    s = sub.add_parser('add', help=tr('create a task'))
    s.add_argument('title')
    s.add_argument('-d', '--desc', default='', help=tr('description for the human, in plain words') + f'; {stdin}')
    s.add_argument('--notes', default='', help=tr('notes for the agent: paths, commands, hypotheses') + f'; {stdin}')
    s.add_argument('-s', '--status', help=tr("column; defaults to the board's first column for new tasks"))
    s.add_argument('-p', '--project', help=tr('defaults to the project of the current directory'))
    s.add_argument('-c', '--component', help=tr('component; defaults to the one of the current directory'))
    s.add_argument('--assign', choices=['human', 'agent', ''], default='')
    s.add_argument('-t', '--tag', action='append', default=[], help=tr('badge (repeatable: -t api -t urgent)'))
    vis = s.add_mutually_exclusive_group()
    vis.add_argument('--hidden', dest='hidden', action='store_true', default=None, help=tr('keep off the board'))
    vis.add_argument(
        '--visible', dest='hidden', action='store_false', help=tr('show on the board even if the epic is hidden')
    )
    s.add_argument('-e', '--epic', type=epic_id, help=tr('epic of the task (E-3 or 3)'))

    s = sub.add_parser('move', help=tr('change status'))
    s.add_argument('id', type=task_ref)
    s.add_argument('status', help=tr("column id, or next to follow the column's link"))
    s.add_argument('-m', '--note', default='', help=tr('note for the status change') + f'; {stdin}')

    s = sub.add_parser('comment', help=tr('add a comment (markdown)'))
    s.add_argument('id', type=task_ref)
    s.add_argument('text', help=stdin)

    s = sub.add_parser('attach', help=tr('attach file(s)'))
    s.add_argument('id', type=task_ref)
    s.add_argument('paths', nargs='+')
    s.add_argument('-n', '--name', help=tr('artifact name (single file only)'))

    s = sub.add_parser('link', help=tr('attach a link (dashboard, document, extra MR)'))
    s.add_argument('id', type=task_ref)
    s.add_argument('url')
    s.add_argument('-n', '--name', default='')

    s = sub.add_parser('note', help=tr('attach a text artifact (report, log) without a file'))
    s.add_argument('id', type=task_ref)
    s.add_argument('name')
    s.add_argument('text', help=stdin)

    s = sub.add_parser('edit', help=tr('change task fields'))
    s.add_argument('id', type=task_ref)
    s.add_argument('--title')
    s.add_argument('--desc', help=tr('description for the human') + f'; {stdin}')
    s.add_argument('--notes', help=tr('replace the notes') + f'; {stdin}')
    s.add_argument('--notes-add', help=tr('append to the notes') + f'; {stdin}')
    s.add_argument('-p', '--project')
    s.add_argument('-c', '--component', help=tr('component (none = clear)'))
    s.add_argument('--assign', choices=['human', 'agent', ''])
    s.add_argument('-e', '--epic', type=epic_id, help=tr('move to an epic (none = remove from the epic)'))
    s.add_argument('--mr', type=mr_arg, help=tr('merge request link (none = unlink)'))

    s = sub.add_parser('mr', help=tr('link a merge request to the task (one link; calling again replaces it)'))
    s.add_argument('id', type=task_ref)
    s.add_argument('url', type=mr_arg, help=tr('MR link, or none to unlink'))

    s = sub.add_parser('epic', help=tr('epics: ls | add | show | edit | tag | publish | hide | close | reopen | rm'))
    esub = s.add_subparsers(dest='epic_cmd', required=True)
    es = esub.add_parser('ls', help=tr('list epics with progress'))
    es.add_argument('-a', '--all', action='store_true', help=tr('include closed'))
    es.add_argument('-t', '--tag', help=tr('only epics with the badge'))
    es.add_argument('-p', '--project', help=tr('project (default: the current one; "all" = every project)'))
    es.add_argument('--json', action='store_true')
    es = esub.add_parser('add', help=tr('create an epic'))
    es.add_argument('title')
    es.add_argument('-d', '--desc', default='', help=tr('description for the human') + f'; {stdin}')
    es.add_argument('--notes', default='', help=tr('notes for the agent') + f'; {stdin}')
    es.add_argument('-t', '--tag', action='append', default=[], help=tr('badge (repeatable)'))
    es.add_argument('--hidden', action='store_true', help=tr('keep the epic tasks off the board until published'))
    es.add_argument('-p', '--project', help=tr('defaults to the current git repository name'))
    es = esub.add_parser('show', help=tr('an epic and its tasks'))
    es.add_argument('id', type=epic_id)
    es.add_argument('--json', action='store_true')
    es = esub.add_parser('edit', help=tr('change an epic'))
    es.add_argument('id', type=epic_id)
    es.add_argument('--title')
    es.add_argument('--desc', help=tr('description for the human') + f'; {stdin}')
    es.add_argument('--notes', help=tr('replace the notes') + f'; {stdin}')
    es.add_argument('--notes-add', help=tr('append to the notes') + f'; {stdin}')
    es.add_argument('-p', '--project')
    add_ids(esub.add_parser('tag', help=tr('epic badges: tandem epic tag E-1 -a api [-r old]')), epic_id)
    for name, help_ in (
        ('publish', tr('show all tasks of the epic on the board')),
        ('hide', tr('hide the epic tasks from the board (new ones are created hidden)')),
        ('close', tr('close the epic')),
        ('reopen', tr('reopen the epic')),
        ('rm', tr('delete the epic (its tasks stay)')),
    ):
        esub.add_parser(name, help=help_).add_argument('id', type=epic_id)

    s = sub.add_parser('cat', help=tr('print the content of an artifact'))
    s.add_argument('artifact_id', type=int)

    add_ids(sub.add_parser('tag', help=tr('add or remove badges: tandem tag 1 2 3 -a api [-r old]')))
    sub.add_parser('tags', help=tr('all badges with task counts'))
    for name, help_ in (('hide', tr('hide tasks from the board')), ('unhide', tr('show tasks on the board'))):
        sub.add_parser(name, help=help_).add_argument('ids', type=task_ref, nargs='+')

    s = sub.add_parser('project', help=tr('projects: show | ls | link | unlink | rename'))
    psub = s.add_subparsers(dest='project_cmd')
    psub.add_parser('show', help=tr('the project of the current directory and how it was detected'))
    ps = psub.add_parser('ls', help=tr('all projects with task counts and linked directories'))
    ps.add_argument('--json', action='store_true')
    ps = psub.add_parser('link', help=tr('link a directory to a project'))
    ps.add_argument('name')
    ps.add_argument('path', nargs='?', default='.', help=tr('directory (default: the current one)'))
    ps.add_argument(
        '-c', '--component', default='', help=tr('component of the project in this directory: backend, frontend, …')
    )
    ps = psub.add_parser('unlink', help=tr('remove the link of a directory'))
    ps.add_argument('path', nargs='?', default='.')
    ps = psub.add_parser('rename', help=tr('rename a project or merge it into another'))
    ps.add_argument('old')
    ps.add_argument('new')
    add_project_parsers(psub)
    sub.add_parser('projects', help=tr('all projects (same as: project ls)'))

    add_parsers(sub)
    sub.add_parser('guide', help=tr('print the working guide for AI agents'))

    s = sub.add_parser('serve', help=tr('start the web board'))
    s.add_argument('--port', type=int, default=port())
    s.add_argument('--host', default='127.0.0.1')
    return p


def run(args: argparse.Namespace) -> None:
    if args.cmd == 'serve':
        print(tr('Board: http://{host}:{port}  (data: {root})', host=args.host, port=args.port, root=Board().root))
        print(tr('Runner errors are logged to {path}', path=Board().root / LOG_FILE))
        uvicorn.run('tandemboard.server:app', host=args.host, port=args.port, log_level='warning')
        return
    if args.cmd == 'guide':
        print_guide()
        return

    board = Board()
    resolve_refs(args, board)
    actor = args.actor
    if actor == 'human' and os.environ.get('TANDEM_RUN_ID'):
        # a board session acts as the agent: this stops a slip, it does not prove who runs the command elsewhere
        raise SystemExit(tr('a board session acts as the agent: --as human is not available here'))
    author = agent_name() if actor == 'agent' else human_name()
    if args.cmd in AGENT_COMMANDS:
        project = None
        if args.cmd == 'prioritize' and args.project is None:
            project = default_project(board)
        elif args.cmd == 'prioritize' and args.project.lower() not in ALL_PROJECTS:
            project = args.project
        elif args.cmd in ('workflow', 'statuses', 'stop', 'resume'):  # a project; -p all: the whole board
            project = project_scope(board, args.project) or None
        run_agents(args, board, actor, author, project)
        return
    match args.cmd:
        case 'epic':
            run_epic(args, board, actor, author)
        case 'project' | 'projects':
            run_project(args, board)
        case 'tag':
            if not args.add and not args.rm:
                raise SystemExit(tr('pass -a BADGE and/or -r BADGE'))
            for tid in args.ids:
                t = board.set_tags(tid, actor, author, add=args.add, remove=args.rm)
                print(f'#{tid}: {", ".join(t["tags"]) or tr("no badges")}')
        case 'hide' | 'unhide':
            for tid in args.ids:
                t = board.update_task(tid, actor, author, hidden=args.cmd == 'hide')
                print(f'#{tid}: {tr("hidden from the board") if t["hidden"] else tr("on the board")}')
        case 'tags':
            tags = board.tags()
            if not tags:
                print(tr('no badges'))
            for tg in tags:
                print(f'{tg["name"]:<20} ' + tr('tasks {n}, epics {e}', n=tg['count'], e=tg['epics']))
        case 'ls':
            # with --epic and no -p, show all tasks of the epic, whatever the current directory
            project = None if args.epic is not None and args.project is None else project_scope(board, args.project)
            tasks = board.list_tasks(
                project=project,
                status=norm_status(args.status, board) if args.status else None,
                epic_id=args.epic,
                tag=args.tag,
                component=args.component,
            )
            if not args.all and not args.status:
                done = {name: board.done_statuses(name) for name in {t['project'] for t in tasks}}
                tasks = [t for t in tasks if t['status'] not in done[t['project']]]
            if args.mine:
                tasks = [t for t in tasks if t['assignee'] == 'agent']
            if args.json:
                print(json.dumps(tasks, ensure_ascii=False, indent=2))
            else:
                if project is not None and args.project is None and args.epic is None:
                    print(tr('project: {v} (-p all for every project)', v=project))
                print_list(tasks, board, {e['id']: f'{e["ref"]} {e["title"]}' for e in board.list_epics()})
        case 'show':
            d = board.detail(args.id)
            if args.json:
                print(json.dumps(d, ensure_ascii=False, indent=2))
            else:
                print_task(d, board)
        case 'add':
            here = detect(board)
            project = args.project
            if project is None and args.epic:  # a task in an epic belongs to the epic's project
                project = board.get_epic(args.epic)['project']
            same_project = project is None or project == here['project']
            component = args.component if args.component is not None else here['component'] if same_project else ''
            t = board.create_task(
                args.title,
                actor,
                author,
                description=read_text(args.desc),
                notes=read_text(args.notes),
                status=norm_status(args.status, board) if args.status else None,
                project=project if project is not None else here['project'],
                component=component,
                assignee=args.assign,
                epic_id=args.epic,
                tags=args.tag,
                hidden=args.hidden,
            )
            where = ' (' + tr('hidden from the board') + ')' if t['hidden'] else ''
            print(tr('{ref} created', ref=t['ref']) + f' [{t["status"]}]{where} {base_url()}/#{t["id"]}')
        case 'move':
            t = board.move(args.id, norm_status(args.status, board), actor, author, note=read_text(args.note))
            print(f'{t["ref"]} → {t["status"]}')
        case 'comment':
            board.comment(args.id, read_text(args.text), actor, author)
            print(f'{board.get_task(args.id)["ref"]}: ' + tr('comment added'))
        case 'attach':
            if args.name and len(args.paths) > 1:
                raise SystemExit(tr('--name works with a single file only'))
            for raw in args.paths:
                path = Path(raw).expanduser()
                if not path.is_file():
                    raise SystemExit(tr('no such file: {path}', path=raw))
                a = board.add_file(args.id, path.read_bytes(), args.name or path.name, actor, author)
                print(f'#{args.id}: @{a["id"]} {a["name"]} (' + tr('{n} bytes', n=a['size']) + ')')
        case 'link':
            a = board.add_link(args.id, args.url, actor, author, name=args.name)
            print(f'#{args.id}: @{a["id"]} {a["url"]}')
        case 'note':
            a = board.add_text(args.id, args.name, read_text(args.text), actor, author)
            print(f'#{args.id}: @{a["id"]} {a["name"]}')
        case 'edit':
            t = board.update_task(
                args.id,
                actor,
                author,
                title=args.title,
                description=read_text(args.desc) if args.desc is not None else None,
                notes=merged_notes(board.get_task(args.id)['notes'], args.notes, args.notes_add),
                project=args.project,
                component=None if args.component is None else mr_arg(args.component),
                assignee=args.assign,
                epic_id=args.epic,
                mr_url=args.mr,
            )
            print(tr('{ref} updated', ref=t['ref']))
        case 'mr':
            t = board.update_task(args.id, actor, author, mr_url=args.url)
            linked = f'{mr_label(t["mr_url"])} {t["mr_url"]}' if t['mr_url'] else tr('unlinked')
            print(f'#{t["id"]}: MR {linked}')
        case 'cat':
            a = board.artifact(args.artifact_id)
            if a['kind'] == 'text':
                sys.stdout.write(a['content'] or '')
            elif a['kind'] == 'link':
                print(a['url'])
            else:
                sys.stdout.buffer.write(board.artifact_path(a).read_bytes())


def run_epic(args: argparse.Namespace, board: Board, actor: str, author: str) -> None:
    match args.epic_cmd:
        case 'ls':
            epics = board.list_epics(include_closed=args.all, project=project_scope(board, args.project))
            if args.tag:
                epics = [e for e in epics if args.tag.lower() in {x.lower() for x in e['tags']}]
            if args.json:
                print(json.dumps(epics, ensure_ascii=False, indent=2))
                return
            if not epics:
                print(tr('no epics'))
            for e in epics:
                c = e['counts']
                busy = busy_summary(c, board, e['project'])
                proj = f' [{e["project"]}]' if e['project'] else ''
                extra = ' (' + tr('closed') + ')' if e['status'] == 'closed' else ''
                extra += ''.join(f' <{x}>' for x in e['tags'])
                progress = f' — {e["done"]}/{e["total"]}' + (f'; {busy}' if busy else '')
                print(f'{e["ref"]:<7} {e["title"]}{proj}{extra}{progress}')
        case 'add':
            e = board.create_epic(
                args.title,
                description=read_text(args.desc),
                project=args.project if args.project is not None else default_project(board),
                notes=read_text(args.notes),
                tags=args.tag,
                tasks_hidden=args.hidden,
            )
            where = ' — ' + tr('its tasks stay off the board until published') if e['tasks_hidden'] else ''
            print(tr('epic {ref} created', ref=e['ref']) + f'{where} {base_url()}/#E{e["id"]}')
        case 'show':
            d = board.epic_detail(args.id)
            if args.json:
                print(json.dumps(d, ensure_ascii=False, indent=2))
            else:
                print_epic(d, board)
        case 'edit':
            desc = read_text(args.desc) if args.desc is not None else None
            notes = merged_notes(board.get_epic(args.id)['notes'], args.notes, args.notes_add)
            board.update_epic(
                args.id, actor, author, title=args.title, description=desc, project=args.project, notes=notes
            )
            print(tr('E-{id} updated', id=args.id))
        case 'tag':
            if not args.add and not args.rm:
                raise SystemExit(tr('pass -a BADGE and/or -r BADGE'))
            for eid in args.ids:
                e = board.set_epic_tags(eid, add=args.add, remove=args.rm)
                print(f'E-{eid}: {", ".join(e["tags"]) or tr("no badges")}')
        case 'publish' | 'hide':
            show = args.epic_cmd == 'publish'
            board.set_epic_board(args.id, show, actor, author)
            print(f'E-{args.id}: ' + (tr('tasks are on the board') if show else tr('tasks are hidden from the board')))
        case 'close' | 'reopen':
            e = board.update_epic(args.id, actor, author, status='closed' if args.epic_cmd == 'close' else 'open')
            print(f'E-{e["id"]}: {tr(EPIC_STATUS_LABELS[e["status"]]).lower()}')
        case 'rm':
            board.delete_epic(args.id)
            print(tr('E-{id} deleted, its tasks are left without an epic', id=args.id))


def run_project(args: argparse.Namespace, board: Board) -> None:
    cmd = 'ls' if args.cmd == 'projects' else (args.project_cmd or 'show')
    match cmd:
        case 'show':
            here = detect(board)
            name, source = here['project'], here['source']
            if here['component']:
                name += f' / {here["component"]}'
            if not name:
                print(tr('no project here: not a git repository and no linked directory'))
                print(tr('link one: tandem project link NAME'))
                return
            print(name)
            print('  ' + tr('from: {v}', v=source))
        case 'ls':
            projects = board.projects_overview()
            if getattr(args, 'json', False):
                print(json.dumps(projects, ensure_ascii=False, indent=2))
                return
            if not projects:
                print(tr('no projects'))
            for p in projects:
                c = p['counts']
                busy = busy_summary(c, board, p['name'])
                name = p['name'] or tr('(no project)')
                print(f'{name:<24} {p["key"]:<6} ' + tr('open {n}', n=p['open']) + (f'; {busy}' if busy else ''))
                for c in p['components']:
                    print(f'  • {c["name"]:<20} ' + tr('open {n}', n=c['open']))
                for link in p['links']:
                    print(f'  ↳ {link["path"]}' + (f'  ({link["component"]})' if link['component'] else ''))
        case 'link':
            path = Path(args.path).expanduser().resolve()
            if not path.is_dir():
                raise SystemExit(tr('no such directory: {path}', path=args.path))
            board.link_dir(str(path), args.name, args.component)
            target = args.name.strip() + (f' / {args.component.strip()}' if args.component.strip() else '')
            print(tr('{path} → project {name}', path=path, name=target))
        case 'unlink':
            path = str(Path(args.path).expanduser().resolve())
            print(
                tr('unlinked {path}', path=path) if board.unlink_dir(path) else tr('{path} was not linked', path=path)
            )
        case 'config':
            run_project_config(args, board, args.project or default_project(board))
        case 'rename':
            moved = board.rename_project(args.old, args.new)
            print(tr('project {old} → {new}, tasks moved: {n}', old=args.old, new=args.new.strip(), n=moved))


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except (NotFoundError, ValueError) as exc:
        raise SystemExit(tr('error: {msg}', msg=exc)) from exc


if __name__ == '__main__':
    main()
