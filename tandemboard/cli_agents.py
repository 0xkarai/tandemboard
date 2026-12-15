"""CLI commands for the workflow, settings, ordering and agent sessions."""

import argparse
import contextlib
import json
import re
import shlex
import sys
import urllib.request
from importlib import resources
from pathlib import Path
from typing import Any

from tandemboard import agents, hooks, live, permissions
from tandemboard.attach import attach
from tandemboard.config import base_url
from tandemboard.context import task_brief
from tandemboard.db import Board
from tandemboard.i18n import tr
from tandemboard.models import PauseState, Run
from tandemboard.runner import Runner, resume_command
from tandemboard.terminal import detected_terminal
from tandemboard.workflow import CLI_LABELS, CLIS, MODES, SESSIONS, TEMPLATES


class TaskRef(str):
    """A task number as typed (55, #55, TAN-12); resolve_refs turns it into the board id once the board is open."""


class EpicRef(str):
    """An epic number inside a project (TAN-E3)."""


def task_ref(raw: str) -> TaskRef:
    if not re.fullmatch(r'#?\d+|[^\W_]\w*-\d+', raw.strip()):
        raise argparse.ArgumentTypeError(tr('not a task number: {raw!r} (expected TAN-12 or 55)', raw=raw))
    return TaskRef(raw.strip())


def resolve_refs(args: argparse.Namespace, board: Board) -> None:
    def one(v: Any) -> Any:
        if isinstance(v, TaskRef):
            return board.resolve(v)
        if isinstance(v, EpicRef):
            return board.resolve(v, epic=True)
        return [one(x) for x in v] if isinstance(v, list) else v

    for k, v in vars(args).items():
        setattr(args, k, one(v))


COMMANDS = {
    'init',
    'workflow',
    'statuses',
    'settings',
    'rank',
    'why',
    'review',
    'permissions',
    'runs',
    'run',
    'stop',
    'resume',
    'prioritize',
    'job',
    'context',
    'hook',
    'skills',
}
SKILLS_DIRS = {'codex': Path.home() / '.agents' / 'skills', 'claude': Path.home() / '.claude' / 'skills'}


def add_parsers(sub: Any) -> None:
    s = sub.add_parser('init', help=tr('set up the board: how you work and what agents should do'))
    s.add_argument('--mode', choices=MODES, help=tr('simple | review | ai (AI reviewer)'))
    s.add_argument('--prioritize', action=argparse.BooleanOptionalAction, default=None)
    s.add_argument('--review', action=argparse.BooleanOptionalAction, default=None, help=tr('AI review of MRs'))
    s.add_argument(
        '--rework', action=argparse.BooleanOptionalAction, default=None, help=tr('agent fixes review comments')
    )
    s.add_argument('--work', action=argparse.BooleanOptionalAction, default=None, help=tr('agent implements its tasks'))
    s.add_argument('--agent', choices=CLIS, help=tr('which agent CLI the board starts: claude, codex or kimi'))
    s.add_argument('--model', help=tr('model for agent sessions ("" = default)'))
    for cli in CLIS:
        s.add_argument(
            f'--{cli}-command',
            metavar='CMD',
            help=tr('command that starts {cli}, e.g. what your alias runs ("" = {cli} on PATH)', cli=cli),
        )
    s.add_argument('--sessions', choices=SESSIONS, help=tr('where agent sessions run: background or terminal'))
    s.add_argument(
        '--terminal',
        help=tr(
            'terminal for sessions: auto, terminal, iterm, warp, ghostty, a path to a terminal, or a command with {cmd}'
        ),
    )
    s.add_argument('--link', metavar='NAME', help=tr('also link the current directory to this project'))
    s.add_argument('-y', '--yes', action='store_true', help=tr('do not ask, use the flags and defaults'))
    s = sub.add_parser('workflow', help=tr('columns of a project and the links between them'))
    s.add_argument('action', nargs='?', choices=['show', 'template', 'reset', 'agent'], default='show')
    s.add_argument('name', nargs='?', help=tr('template to apply; for agent: the column'))
    s.add_argument('agent', nargs='?', choices=[*CLIS, 'none'], help=tr("agent CLI for the column's job"))
    s.add_argument(
        '--move', action='append', default=[], metavar='OLD=NEW', help=tr('where to move tasks of removed columns')
    )
    s.add_argument(
        '-p', '--project', help=tr('defaults to the project of the current directory; "all" = the board columns')
    )
    s.add_argument(
        '--all-projects', action='store_true', help=tr('give every project these columns, also those with their own')
    )
    s = sub.add_parser('statuses', help=tr('list statuses'))
    s.add_argument('-p', '--project', help=tr('defaults to the project of the current directory'))

    s = sub.add_parser('settings', help=tr('board settings: show | set KEY VALUE'))
    s.add_argument('action', nargs='?', choices=['show', 'set'], default='show')
    s.add_argument('key', nargs='?', help='e.g. agent.model, agent.max_rounds, features.agent_jobs')
    s.add_argument('value', nargs='?', help=tr('JSON value or plain text'))

    s = sub.add_parser('rank', help=tr('put tasks on top of their column in this order'))
    s.add_argument('ids', type=task_ref, nargs='+')

    s = sub.add_parser('why', help=tr("one-line reason for the task's place in the column"))
    s.add_argument('id', type=task_ref)
    s.add_argument('text')

    s = sub.add_parser('review', help=tr('record the AI review verdict and move the task on'))
    s.add_argument('id', type=task_ref)
    s.add_argument('verdict', choices=['approve', 'changes'])
    s.add_argument('-m', '--summary', required=True, help=tr('short summary for the human ("-" reads stdin)'))

    s = sub.add_parser('permissions', help=tr('what agent sessions may read, change and send, before they start'))
    s.add_argument('-p', '--project', help=tr('defaults to the project of the current directory; "all" = the board'))

    s = sub.add_parser('runs', help=tr('agent sessions started by the board'))
    s.add_argument('-t', '--task', type=task_ref)
    s.add_argument('-n', '--limit', type=int, default=20)

    s = sub.add_parser('run', help=tr('one agent session: details, log, how to open it'))
    s.add_argument('id', type=int)
    s.add_argument('--log', action='store_true', help=tr('print the full log'))
    s.add_argument('--cancel', action='store_true', help=tr('stop the session'))
    s.add_argument('-f', '--follow', action='store_true', help=tr('watch the session live, then continue it'))
    s.add_argument('--attach', action='store_true', help=argparse.SUPPRESS)  # run in the window the board opened

    s = sub.add_parser('stop', help=tr('stop every agent session and pause the queue (of a project or the board)'))
    s.add_argument('-p', '--project', help=tr('project (default: the current one; "all" = the whole board)'))
    s.add_argument('-y', '--yes', action='store_true', help=tr('do not ask for confirmation'))

    s = sub.add_parser('resume', help=tr('let the paused queue start agent sessions again'))
    s.add_argument('-p', '--project', help=tr('project (default: the current one; "all" = the whole board)'))

    s = sub.add_parser('prioritize', help=tr('ask an agent to order a column (needs `tandem serve` running)'))
    s.add_argument('-p', '--project', help=tr('project (default: the current one; "all" = every project)'))
    s.add_argument('-s', '--status', help=tr('column (default: the first queue column)'))
    s.add_argument('-m', '--extra', default='', help=tr('extra requirements for the order'))

    s = sub.add_parser('job', help=tr("start the agent job of the task's column now"))
    s.add_argument('id', type=task_ref)

    s = sub.add_parser('context', help=tr('task brief for an agent: description, notes, comments, earlier sessions'))
    s.add_argument('id', type=task_ref)

    s = sub.add_parser('hook', help=tr('Claude Code hooks (used by the plugin and by board sessions)'))
    s.add_argument('event', choices=sorted([*hooks.EVENTS, 'codex-turn']))
    s.add_argument('payload', nargs='?', default='', help=argparse.SUPPRESS)  # Codex notify passes JSON here

    s = sub.add_parser('skills', help=tr('install the Tandem skills for Codex (and other agents that read skills)'))
    s.add_argument('action', choices=['install'], nargs='?', default='install')
    s.add_argument(
        '--for',
        dest='target',
        choices=sorted(SKILLS_DIRS),
        default='codex',
        help=tr('codex = ~/.agents/skills, claude = ~/.claude/skills (if you do not use the plugin)'),
    )


def add_project_parsers(psub: Any) -> None:
    ps = psub.add_parser('config', help=tr('agent settings of a project: model, tools, rules for each job'))
    ps.add_argument('key', nargs='?', help='key | model | allowed_tools | rules.review | rules.rework | rules.work | …')
    ps.add_argument('value', nargs='?', help=tr('a skill like /review-mr, a file path, or the rules as text'))
    ps.add_argument('-p', '--project', help=tr('defaults to the project of the current directory'))


def parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def dotted(key: str, value: Any) -> dict[str, Any]:
    *parents, last = key.split('.')
    out: dict[str, Any] = {last: value}
    for part in reversed(parents):
        out = {part: out}
    return out


def server_up() -> bool:
    try:
        with urllib.request.urlopen(f'{base_url()}/api/meta', timeout=1):  # the local board URL
            return True
    except OSError:
        return False


def print_columns(board: Board, project: str | None = None, header: bool = False) -> None:
    if header and project:
        own = project in board.project_columns()
        print(
            tr('Columns of {project}: its own', project=project)
            if own
            else tr('Columns of {project}: the board columns', project=project)
        )
    elif header:
        print(tr('Board columns: for every project without columns of its own'))
    for c in board.columns(project):
        links = []
        if c['next']:
            links.append(f'→ {c["next"]}')
        if c['job']:
            links.append(tr('agent: {job}', job=c['job']) + (f' ({c["agent"]})' if c.get('agent') else ''))
        if c['on_changes']:
            links.append(tr('changes → {to}', to=c['on_changes']))
        if c['on_fail']:
            links.append(tr('fail → {to}', to=c['on_fail']))
        print(f'{c["id"]:<14} {board.status_label(c["id"], project):<16} [{c["role"]}]  ' + '  '.join(links))


def set_column_agent(board: Board, project: str | None, column: str | None, cli: str | None) -> None:
    """`tandem workflow agent COLUMN CLI`: the agent CLI that runs the job of a column, in the project's own columns
    or, for a project that has none, in the board's."""
    if not column or not cli:
        raise SystemExit(tr('usage: tandem workflow agent COLUMN {clis}|none', clis='|'.join(CLIS)))
    target = project if project and project in board.project_columns() else None
    cols = [dict(c) for c in board.columns(target)]
    found = next((c for c in cols if c['id'] == column), None)
    if found is None:
        raise SystemExit(tr('unknown column {id}', id=column))
    if not found['job']:
        raise SystemExit(tr('column {id} starts no agent job', id=column))
    found['agent'] = '' if cli == 'none' else cli
    board.update_settings({'columns': cols}, project=target)
    print_columns(board, target, header=True)


def print_run(run: Run, full: bool = False, commands: dict[str, str] | None = None) -> None:
    task = f'#{run["task_id"]}' if run['task_id'] else (run['project'] or '—')
    cost = f' ${run["cost_usd"]:.2f}' if run['cost_usd'] else ''
    print(f'run {run["id"]:<4} {run["kind"]:<10} {task:<6} {run["status"]:<9} {run["created_at"][:16]}{cost}')
    if not full:
        return
    if cmd := resume_command(run, commands):
        print('  ' + tr('open the session: {cmd}', cmd=cmd))
    if run['log_path']:
        print('  ' + tr('log: {path}', path=run['log_path']))
    if run['result']:
        print('\n' + '\n'.join('  ' + ln for ln in run['result'].splitlines()))


def ask(question: str, default: bool) -> bool:
    hint = tr('[Y/n]') if default else tr('[y/N]')
    answer = input(f'{question} {hint} ').strip().lower()
    return default if not answer else answer[0] in ('y', 'д')


def choose(question: str, options: list[tuple[str, str]], default: str) -> str:
    print(question)
    for i, (key, text) in enumerate(options, 1):
        mark = '*' if key == default else ' '
        print(f'  {i}{mark} {text}')
    answer = input(tr('Choose 1-{n} [{d}]: ', n=len(options), d=[k for k, _ in options].index(default) + 1)).strip()
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1][0]
    return default


def install_skills(target: str) -> list[Path]:
    dest = SKILLS_DIRS[target]
    packaged = resources.files('tandemboard').joinpath('skills')
    source: Any = packaged if packaged.is_dir() else Path(__file__).resolve().parent.parent / 'skills'  # dev checkout
    out = []
    for skill in source.iterdir():
        if not skill.is_dir():
            continue
        folder = dest / skill.name
        folder.mkdir(parents=True, exist_ok=True)
        for f in skill.iterdir():
            if f.is_file():
                (folder / f.name).write_bytes(f.read_bytes())
        out.append(folder)
    return out


def ask_commands(commands: dict[str, str]) -> dict[str, str]:
    """No agent CLI on PATH: the human may start one through an alias or a full path. Ask for that command."""
    print(tr('Neither Claude Code nor Codex found on PATH.'))
    print(tr('If you start one with an alias or from another folder, type the command it runs (Enter to skip).'))
    print(tr('`type claude` or `alias` in your shell shows what an alias runs.'))
    out = dict(commands)
    for cli, label in (('claude', 'Claude Code'), ('codex', 'Codex')):
        answer = input(tr('Command for {name}: ', name=label)).strip()
        if not answer:
            continue
        if agents.available(cli, answer):
            out[cli] = answer
        else:
            print(tr('{cmd} not found: skipped. Set it later in Settings → Agents.', cmd=answer))
    return out


def init_commands(args: argparse.Namespace, board: Board, interactive: bool) -> dict[str, str]:
    commands = dict(board.settings()['agent']['commands'])
    for cli in CLIS:
        value = getattr(args, f'{cli}_command')
        if value is not None:
            commands[cli] = value.strip()
    if interactive and not agents.installed(commands):
        commands = ask_commands(commands)
    board.update_settings({'agent': {'commands': commands}})
    return commands


def choose_cli(args: argparse.Namespace, interactive: bool, commands: dict[str, str] | None = None) -> str | None:
    found = agents.installed(commands)
    if args.agent:
        return str(args.agent)
    if len(found) < 2 or not interactive:
        return found[0] if found else None
    return choose(
        tr('Which agent should the board start for its jobs?'),
        [(c, CLI_LABELS[c]) for c in found],
        found[0],
    )


def run_init(args: argparse.Namespace, board: Board) -> None:
    interactive = not args.yes and sys.stdin.isatty()
    commands = init_commands(args, board, interactive)
    has_agent = bool(agents.installed(commands))
    mode = args.mode
    if mode is None:
        mode = 'ai' if has_agent else 'review'
        if interactive:
            print(tr('Tandem board setup. Enter keeps the suggested answer.') + '\n')
            mode = choose(
                tr('How do you work with tasks?'),
                [
                    ('simple', tr('Simple: To do → In progress → Done')),
                    ('review', tr('With review: … → Review → Done, plus Backlog and Blocked')),
                    ('ai', tr('With an AI reviewer: … → AI review ⇄ Rework → Human review → Done')),
                ],
                mode,
            )
    if not has_agent:
        print(tr('Neither Claude Code nor Codex found: agent features stay off until you install one.'))
    cli = choose_cli(args, interactive, commands)
    if cli:
        board.update_settings({'agent': {'cli': cli}})

    def flag(value: bool | None, question: str, default: bool, available: bool = True) -> bool:
        if not available or not has_agent:
            return False
        if value is not None:
            return value
        return ask(question, default) if interactive else default

    ai = mode == 'ai'
    prioritize = flag(args.prioritize, tr('Add a "Prioritize" button that lets an agent order the backlog?'), True)
    review = flag(args.review, tr('Let an AI reviewer check merge requests?'), True, ai)
    rework = flag(args.rework, tr('Let an agent fix the review comments and send the task back?'), True, ai and review)
    work = flag(args.work, tr('Let an agent implement tasks assigned to it when they reach "In progress"?'), False)
    sessions, terminal = args.sessions, args.terminal
    if (review or rework or work) and sessions is None and interactive:
        sessions = choose(
            tr('Where should agent sessions run?'),
            [
                ('background', tr('In the background: you see the result, the log and a "Watch live" button')),
                ('terminal', tr('In a terminal window: you watch the agent work and can step in')),
            ],
            'background',
        )
    if sessions == 'terminal' and terminal is None and interactive and sys.platform == 'darwin':
        found = detected_terminal()
        terminal = choose(
            tr('Which terminal should open?'),
            [
                ('auto', tr('The one the board is started from (now: {name})', name=found)),
                ('terminal', 'Terminal'),
                ('iterm', 'iTerm'),
                ('warp', 'Warp'),
                ('ghostty', 'Ghostty'),
            ],
            'auto',
        )
    board.setup(
        mode,
        prioritize=prioritize,
        review=review,
        rework=rework,
        work=work,
        model=args.model,
        sessions=sessions,
        terminal=terminal,
    )
    if args.link:
        board.link_dir(str(Path.cwd().resolve()), args.link)
    print('\n' + tr('Columns:'))
    print_columns(board)
    print('\n' + tr('Done. Open the board: tandem serve → {url}', url=base_url()))
    if not board.project_dirs():
        print(tr('Next: in each repository run `tandem project link NAME` so agents know where the code is.'))


def run_agents(args: argparse.Namespace, board: Board, actor: str, author: str, project: str | None) -> None:
    match args.cmd:
        case 'init':
            run_init(args, board)
        case 'statuses':
            print_columns(board, project)
        case 'workflow' if args.action == 'show':
            print_columns(board, project, header=True)
        case 'workflow' if args.action == 'reset':
            if not project:
                raise SystemExit(tr('choose a project: tandem workflow reset -p NAME'))
            board.reset_columns(project)
            print_columns(board, project, header=True)
        case 'workflow' if args.action == 'agent':
            set_column_agent(board, project, args.name, args.agent)
        case 'workflow':
            if args.name not in TEMPLATES:
                raise SystemExit(tr('choose a template: {names}', names=', '.join(sorted(TEMPLATES))))
            moves = dict(m.split('=', 1) for m in args.move if '=' in m)
            target = None if args.all_projects else project
            board.update_settings(
                {'columns': TEMPLATES[args.name]}, moves=moves, project=target, all_projects=args.all_projects
            )
            print_columns(board, target, header=True)
        case 'settings':
            if args.action == 'set':
                if not args.key or args.value is None:
                    raise SystemExit(tr('usage: tandem settings set KEY VALUE'))
                board.update_settings(dotted(args.key, parse_value(args.value)))
            settings = board.settings()
            print(json.dumps({k: v for k, v in settings.items() if k != 'columns'}, ensure_ascii=False, indent=2))
        case 'rank':
            board.reorder(args.ids)
            print(tr('order updated'))
        case 'why':
            board.set_rank_note(args.id, args.text)
        case 'review':
            task = board.get_task(args.id)
            column = board.column(task['status'], task['project'])
            target = column['next'] if args.verdict == 'approve' else column['on_changes']
            if not target:
                raise SystemExit(tr('column {id} has no link for this verdict', id=column['id']))
            summary = args.summary if args.summary != '-' else sys.stdin.read()
            board.move(args.id, target, actor, author, note=summary, data={'verdict': args.verdict})
            print(f'#{args.id} → {target}')
        case 'permissions':
            print_permissions(board, project)
        case 'runs':
            runs = board.list_runs(task_id=args.task, limit=args.limit)
            paused = board.pause_state()
            if paused['board'] or paused['projects']:
                print(tr('The queue is paused: {what}. `tandem resume` lets it go on.', what=paused_text(paused)))
            if not runs:
                print(tr('no agent sessions yet'))
            for r in runs:
                print_run(r)
        case 'run':
            if args.attach:
                raise SystemExit(attach(board, args.id))
            if args.follow:
                with contextlib.suppress(KeyboardInterrupt):
                    live.follow(board, args.id)
                return
            if args.cancel:
                Runner(board).cancel(args.id)
            run = board.get_run(args.id)
            print_run(run, full=True, commands=board.settings()['agent']['commands'])
            if args.log and run['log_path']:
                print('\n' + Path(run['log_path']).read_text(encoding='utf-8', errors='replace'))
        case 'stop':
            run_stop(board, project, args.yes)
        case 'resume':
            state = Runner(board).resume(project)
            print(tr('The queue goes on: {scope}.', scope=scope_name(project)))
            if state['board'] or state['projects']:
                print(tr('Still paused: {what}.', what=paused_text(state)))
            print(
                tr('Interrupted sessions are not restarted: continue them with `tandem run ID -f` or `tandem job ID`.')
            )
        case 'prioritize':
            run = Runner(board).queue_prioritize(project or '', args.status, args.extra)
            print(tr('prioritization queued: run {id}', id=run['id']))
            if not server_up():
                print(tr('the board is not running: start `tandem serve` and the session will start'))
        case 'context':
            print(task_brief(board, args.id), end='')
        case 'hook':
            hooks.run(args.event, args.payload)
        case 'skills':
            for folder in install_skills(args.target):
                print(tr('installed: {path}', path=folder))
            if args.target == 'codex':
                print(tr('Codex picks them up in new sessions: ask it to "set up tandem" or mention a task number.'))
        case 'job':
            run = Runner(board).start_job(args.id)
            print(tr('{job} queued: run {id}', job=run['kind'], id=run['id']))
            if not server_up():
                print(tr('the board is not running: start `tandem serve` and the session will start'))


def print_permissions(board: Board, project: str | None) -> None:
    """What every job of the project's columns may do, as the board would start it now."""
    settings = board.settings()
    jobs = permissions.project_profiles(
        settings,
        board.project_settings(project) if project else None,
        board.columns(project),
        task_clis=board.task_clis(project or None),
    )
    print(tr('Agent sessions of project {name}', name=project) if project else tr('Agent sessions of the board'))
    if not jobs:
        print(tr('No column starts an agent session.'))
    for item in jobs:
        print(f'\n{tr(permissions.title(item))} · {agents.adapter(item["cli"]).label}')
        for key, label in permissions.SECTIONS:
            for i, line in enumerate(item[key]):
                print(f'  {tr(label) if i == 0 else "":<10} {tr(line)}')
        for line in item['warnings']:
            print(f'  ! {tr(line)}')
        for gap in item['gaps']:
            state = tr('allowed by you') if gap['accepted'] else tr('waits for your decision')
            print(f'  !! {tr(gap["text"])} ({state})')
    if any(not g['accepted'] for item in jobs for g in item['gaps']):
        print(
            '\n'
            + tr(
                'To allow it anyway: tandem settings set agent.accepted_gaps \'["{gap}"]\'', gap=permissions.CODEX_FORGE
            )
        )
    print('\n' + tr('Reviewer token: set TANDEM_REVIEW_GH_TOKEN or TANDEM_REVIEW_GITLAB_TOKEN before `tandem serve`.'))


def scope_name(scope: str | None) -> str:
    return tr('the whole board') if scope is None else tr('project {name}', name=scope)


def paused_text(state: PauseState) -> str:
    return tr('the whole board') if state['board'] else ', '.join(state['projects'])


def run_stop(board: Board, scope: str | None, yes: bool) -> None:
    runner = Runner(board)
    found = runner.affected(scope)
    print(
        tr(
            'Stop all in {scope}: {running} running, {queued} queued.',
            scope=scope_name(scope),
            running=found['running'],
            queued=found['queued'],
        )
    )
    if not yes and sys.stdin.isatty() and not ask(tr('Stop them and pause the queue?'), False):
        print(tr('nothing stopped'))
        return
    out = runner.stop_all(scope)
    for run in out['stopped']:
        print_run(run)
    print(tr('Stopped: {n}. The queue is paused ({queued} waiting).', n=len(out['stopped']), queued=len(out['queued'])))
    print(tr('Resume: `tandem resume{flag}`', flag=' -p all' if scope is None else f' -p {shlex.quote(scope)}'))


def run_project_config(args: argparse.Namespace, board: Board, project: str) -> None:
    if not project:
        raise SystemExit(tr('no project here: not a git repository and no linked directory'))
    if args.key:
        if args.value is None:
            raise SystemExit(tr('usage: tandem project config KEY VALUE'))
        value = parse_value(args.value)
        if args.key == 'allowed_tools' and isinstance(value, str):
            value = [t.strip() for t in value.split(',')]
        board.update_project_settings(project, dotted(args.key, value))
    print(json.dumps({'project': project, **board.project_settings(project)}, ensure_ascii=False, indent=2))
