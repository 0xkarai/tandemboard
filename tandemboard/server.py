"""Web board: REST API plus a single-page UI. Everything done in the browser is recorded as the human."""

import os
import shlex
import shutil
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from tandemboard import __version__, agents, live, permissions, terminal
from tandemboard.config import human_name
from tandemboard.context import task_brief
from tandemboard.db import ASSIGNEES, EPIC_STATUS_LABELS, EPIC_STATUSES, Board, NotFoundError
from tandemboard.i18n import explicit_lang, tr
from tandemboard.models import Column, Features, ProjectSettings, Run, Settings, Task
from tandemboard.prompts import find_rules
from tandemboard.runner import Runner, agent_available, resume_command
from tandemboard.workflow import CLIS, MODES, ROLES, TEMPLATES, deep_merge, needs_human, normalize_agent, preset

STATIC = Path(__file__).parent / 'static'
HUMAN = human_name()
# Artifacts (HTML, SVG) are served from the same origin, so the sandbox keeps them from running scripts.
RAW_HEADERS = {'Content-Security-Policy': 'sandbox', 'X-Content-Type-Options': 'nosniff'}

LOCAL_HOSTS = {'127.0.0.1', 'localhost', '[::1]', 'testserver'}
SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS'}

board = Board()
_runner: Runner | None = None


def runner() -> Runner:
    global _runner
    if _runner is None or _runner.board is not board:
        _runner = Runner(board)
    return _runner


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if os.environ.get('TANDEM_RUNNER', '1') != '0':
        runner().start()
    yield
    if _runner is not None:
        _runner.stop()


app = FastAPI(title='Tandem board', version=__version__, lifespan=lifespan)
app.mount('/static', StaticFiles(directory=STATIC), name='static')


def host_name(header: str) -> str:
    header = header.strip().lower()
    return header.split(']')[0] + ']' if header.startswith('[') else header.rsplit(':', 1)[0]


@app.middleware('http')
async def local_only(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """The board can start agents, so other websites must not be able to drive it from the user's browser.

    Host check: blocks DNS rebinding. X-Tandem header on writes: a cross-site form or fetch cannot set it without a
    CORS preflight, which this server never allows.
    """
    if host_name(request.headers.get('host', '')) not in LOCAL_HOSTS:
        return JSONResponse({'detail': 'forbidden host'}, status_code=403)
    if request.method not in SAFE_METHODS and request.headers.get('x-tandem') != '1':
        return JSONResponse({'detail': 'missing X-Tandem header'}, status_code=403)
    return await call_next(request)


@app.exception_handler(NotFoundError)
async def not_found(_: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse({'detail': str(exc)}, status_code=404)


@app.exception_handler(ValueError)
async def bad_value(_: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse({'detail': str(exc)}, status_code=400)


class TaskCreate(BaseModel):
    title: str
    description: str = ''
    status: str | None = None
    project: str = ''
    assignee: str = ''
    epic_id: int | None = None
    notes: str = ''
    tags: list[str] = []
    hidden: bool | None = None  # None follows the epic
    component: str = ''
    cli: str = ''  # agent CLI for the task's sessions, '' = the project's or the board's agent


class TaskPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    notes: str | None = None
    project: str | None = None
    assignee: str | None = None
    epic_id: int | None = None  # 0 removes the task from its epic
    mr_url: str | None = None  # '' unlinks the MR
    hidden: bool | None = None
    component: str | None = None
    cli: str | None = None  # '' = the project's or the board's agent


class TagsChange(BaseModel):
    add: list[str] = []
    remove: list[str] = []


class EpicCreate(BaseModel):
    title: str
    description: str = ''
    project: str = ''
    notes: str = ''
    tags: list[str] = []
    tasks_hidden: bool = False


class EpicBoard(BaseModel):
    show: bool


class EpicPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    notes: str | None = None
    project: str | None = None
    status: str | None = None


class ProjectRename(BaseModel):
    old: str
    new: str


class Move(BaseModel):
    status: str
    note: str = ''


class Comment(BaseModel):
    body: str


class Link(BaseModel):
    url: str
    name: str = ''


@app.get('/')
def index() -> FileResponse:
    return FileResponse(STATIC / 'index.html', headers={'Cache-Control': 'no-store'})


def labelled(cols: list[Column], project: str | None = None) -> list[dict[str, Any]]:
    """Columns with the title to show (`label`) and the one the human set (`custom_label`, '' = built-in)."""
    return [{**c, 'custom_label': c['label'], 'label': board.status_label(c['id'], project)} for c in cols]


@app.get('/api/meta')
def meta() -> dict[str, Any]:
    commands = board.settings()['agent']['commands']
    return {
        'statuses': labelled(board.columns()),
        # projects with columns of their own (their own flow); the rest use `statuses`
        'project_statuses': {name: labelled(cols, name) for name, cols in board.project_columns().items()},
        'roles': list(ROLES),
        'templates': {name: cols for name, cols in TEMPLATES.items()},
        'settings': board.settings(),
        'agent_available': agent_available(commands=commands),
        'agents_installed': agents.installed(commands),
        'terminal_detected': terminal.detected_terminal(),  # what 'auto' opens
        'platform': sys.platform,
        'assignees': list(ASSIGNEES),
        'epic_statuses': [{'id': s, 'label': tr(EPIC_STATUS_LABELS[s])} for s in EPIC_STATUSES],
        'projects': board.projects(),
        'tags': board.tags(),
        'lang': explicit_lang(),
        'version': __version__,
    }


@app.get('/api/tasks')
def list_tasks(
    project: str | None = None,
    status: str | None = None,
    epic: int | None = None,
    tag: str | None = None,
    component: str | None = None,
    inbox: bool = False,
) -> list[Task]:
    return board.list_tasks(project=project, status=status, epic_id=epic, tag=tag, component=component, inbox=inbox)


@app.post('/api/tasks', status_code=201)
def create_task(body: TaskCreate) -> Task:
    return board.create_task(actor='human', author=HUMAN, **body.model_dump())


@app.get('/api/tasks/{task_id}')
def task_detail(task_id: int) -> dict[str, Any]:
    return board.detail(task_id)


@app.get('/api/tasks/{task_id}/context')
def task_context(task_id: int) -> dict[str, Any]:
    """The brief an agent gets, and commands that start a session with it in the project's folder."""
    task = board.get_task(task_id)
    cwd = runner().workdir(task['project'], task['component'])
    where = f'cd {shlex.quote(str(cwd))} && ' if cwd else ''
    ask = f'Work on Tandem task #{task_id}. Brief: '
    custom = board.settings()['agent']['commands']
    flags = {'kimi': ['-p']}  # Kimi takes a prompt only in print mode
    commands = {
        cli: f'{where}{agents.shell_join([*agents.command(cli, custom.get(cli, "")), *flags.get(cli, [])])} '
        f'"{ask}$(tandem context {task_id})"'
        for cli in CLIS
    }
    return {'brief': task_brief(board, task_id), 'dir': str(cwd) if cwd else '', 'commands': commands}


@app.patch('/api/tasks/{task_id}')
def patch_task(task_id: int, body: TaskPatch) -> Task:
    return board.update_task(task_id, 'human', HUMAN, **body.model_dump(exclude_none=True))


@app.delete('/api/tasks/{task_id}', status_code=204)
def delete_task(task_id: int) -> Response:
    board.delete_task(task_id)
    return Response(status_code=204)


@app.post('/api/tasks/{task_id}/move')
def move_task(task_id: int, body: Move) -> Task:
    return board.move(task_id, body.status, 'human', HUMAN, note=body.note)


@app.post('/api/tasks/{task_id}/tags')
def change_tags(task_id: int, body: TagsChange) -> Task:
    return board.set_tags(task_id, 'human', HUMAN, add=body.add, remove=body.remove)


@app.post('/api/tasks/{task_id}/comments', status_code=201)
def add_comment(task_id: int, body: Comment) -> dict[str, str]:
    board.comment(task_id, body.body, 'human', HUMAN)
    return {'ok': 'true'}


@app.post('/api/tasks/{task_id}/files', status_code=201)
async def upload(task_id: int, file: UploadFile) -> dict[str, Any]:
    content = await file.read()
    return board.add_file(task_id, content, file.filename or 'file', 'human', HUMAN, mime=file.content_type)


@app.post('/api/tasks/{task_id}/links', status_code=201)
def add_link(task_id: int, body: Link) -> dict[str, Any]:
    return board.add_link(task_id, body.url, 'human', HUMAN, name=body.name)


@app.get('/api/projects')
def projects() -> list[dict[str, Any]]:
    return board.projects_overview()


@app.post('/api/projects/rename')
def rename_project(body: ProjectRename) -> dict[str, int]:
    return {'moved': board.rename_project(body.old, body.new)}


@app.get('/api/epics')
def list_epics(project: str | None = None) -> list[dict[str, Any]]:
    return board.list_epics(project=project)


@app.post('/api/epics', status_code=201)
def create_epic(body: EpicCreate) -> dict[str, Any]:
    return board.create_epic(**body.model_dump())


@app.get('/api/epics/{epic_id}')
def epic_detail(epic_id: int) -> dict[str, Any]:
    return board.epic_detail(epic_id)


@app.patch('/api/epics/{epic_id}')
def patch_epic(epic_id: int, body: EpicPatch) -> dict[str, Any]:
    return board.update_epic(epic_id, 'human', HUMAN, **body.model_dump(exclude_none=True))


@app.post('/api/epics/{epic_id}/tags')
def change_epic_tags(epic_id: int, body: TagsChange) -> dict[str, Any]:
    return board.set_epic_tags(epic_id, add=body.add, remove=body.remove)


@app.post('/api/epics/{epic_id}/board')
def epic_board(epic_id: int, body: EpicBoard) -> dict[str, Any]:
    return board.set_epic_board(epic_id, body.show, 'human', HUMAN)


@app.delete('/api/epics/{epic_id}', status_code=204)
def delete_epic(epic_id: int) -> Response:
    board.delete_epic(epic_id)
    return Response(status_code=204)


@app.get('/api/artifacts/{artifact_id}/raw', response_model=None)
def artifact_raw(artifact_id: int, download: bool = False) -> Response:
    art = board.artifact(artifact_id)
    if art['kind'] == 'text':
        return PlainTextResponse(art['content'] or '', headers=RAW_HEADERS)
    if art['kind'] == 'link':
        raise HTTPException(400, tr('this artifact is a link, not a file'))
    path = board.artifact_path(art)
    if not path.is_file():
        raise HTTPException(404, tr('the artifact file is missing on disk'))
    return FileResponse(
        path,
        media_type=art['mime'] or 'application/octet-stream',
        filename=art['name'],
        content_disposition_type='attachment' if download else 'inline',
        headers=RAW_HEADERS,
    )


# ---------- settings, order, agent sessions ----------


class SettingsPatch(BaseModel):
    columns: list[dict[str, Any]] | None = None
    features: dict[str, Any] | None = None
    agent: dict[str, Any] | None = None
    onboarded: bool | None = None
    moves: dict[str, str] = {}
    project: str | None = None  # columns for this project only; None = the board columns
    all_projects: bool = False  # the board columns for every project, also those with columns of their own


class Rank(BaseModel):
    ids: list[int]


class Prioritize(BaseModel):
    project: str = ''
    column: str = ''
    extra: str = ''


def run_view(run: Run) -> dict[str, Any]:
    out = {k: v for k, v in run.items() if k != 'prompt'}
    out['resume'] = resume_command(run, board.settings()['agent']['commands'])
    return out


@app.get('/api/settings')
def get_settings() -> Settings:
    return board.settings()


@app.patch('/api/settings')
def patch_settings(body: SettingsPatch) -> Settings:
    patch = body.model_dump(exclude_none=True, exclude={'moves', 'project', 'all_projects'})
    return board.update_settings(patch, moves=body.moves, project=body.project, all_projects=body.all_projects)


@app.delete('/api/project-columns')
def reset_project_columns(project: str) -> dict[str, bool]:
    """The project goes back to the board columns."""
    board.reset_columns(project)
    return {'ok': True}


@app.get('/api/project-settings')
def get_project_settings(project: str) -> dict[str, Any]:
    """Settings plus what the agent would use right now for each job (rules found in the linked directory)."""
    settings = board.project_settings(project)
    cwd = runner().workdir(project, '')
    detected = {kind: find_rules(kind, settings['rules'][kind], cwd)[1] for kind in settings['rules']}
    return {**settings, 'detected': detected, 'dir': str(cwd) if cwd else ''}


class ProjectSettingsPatch(BaseModel):
    """Fields left out (None) keep their value; '' means the board's choice (see models.ProjectSettings)."""

    key: str | None = None
    cli: str | None = None
    sessions: str | None = None
    model: str | None = None
    allowed_tools: list[str] | None = None
    rules: dict[str, str] | None = None  # per job: work, review, rework, prioritize


@app.patch('/api/project-settings')
def patch_project_settings(project: str, body: ProjectSettingsPatch) -> ProjectSettings:
    return board.update_project_settings(project, body.model_dump(exclude_none=True))


@app.post('/api/rank')
def rank(body: Rank) -> dict[str, bool]:
    board.reorder(body.ids)
    return {'ok': True}


@app.get('/api/runs')
def list_runs(
    task: int | None = None, limit: int = 50, tray: bool = False, project: str | None = None
) -> list[dict[str, Any]]:
    runs = board.list_runs(task_id=task, limit=min(limit, 200), tray=tray, project=project)
    return [run_view(r) for r in runs]


@app.post('/api/runs/clear')
def clear_runs(project: str | None = None) -> dict[str, int]:
    """Clear finished sessions from the header tray; with `project`, only that project's (`''` is no project)."""
    return {'cleared': board.dismiss_runs(project)}


@app.get('/api/runs/{run_id}')
def get_run(run_id: int) -> dict[str, Any]:
    return run_view(board.get_run(run_id))


@app.get('/api/runs/{run_id}/log')
def run_log(run_id: int, pretty: bool = False) -> PlainTextResponse:
    run = board.get_run(run_id)
    path = live.log_of(run)
    text = path.read_text(encoding='utf-8', errors='replace')[-400_000:] if path and path.is_file() else ''
    if pretty:
        text = live.pretty(run['cli'], text[text.find('\n') + 1 :] if len(text) == 400_000 else text)
    return PlainTextResponse(text, headers=RAW_HEADERS)


@app.post('/api/runs/{run_id}/terminal')
def open_run_terminal(run_id: int) -> dict[str, Any]:
    """Open a terminal window that follows the session live and then offers to continue it."""
    board.get_run(run_id)
    command = terminal.follow_command(run_id, board.root)
    return {'opened': terminal.open_window(command, board.settings()['agent']['terminal']), 'command': command}


@app.get('/api/attention')
def attention(after: int = 0) -> dict[str, Any]:
    """Tasks that agents just handed to the human: moved to a human review column or to a waiting column."""
    last = board.last_event_id()
    if after <= 0 or after > last:
        return {'last': last, 'items': []}
    items = []
    for e in board.events_after(after, 'status'):
        if e['actor'] == 'human':
            continue
        try:
            task = board.get_task(e['task_id'])
        except NotFoundError:
            continue
        cols = board.columns(task['project'])
        needs_you = {c['id'] for c in cols if needs_human(c)}
        if task['status'] == e['data'].get('to') and task['status'] in needs_you:
            items.append(
                {
                    'task_id': task['id'],
                    'ref': task['ref'],
                    'title': task['title'],
                    'project': task['project'],
                    'status': task['status'],
                    'label': board.status_label(task['status'], task['project']),
                    'note': e['body'],
                }
            )
    return {'last': last, 'items': items}


class StopAll(BaseModel):
    project: str | None = None  # None = the whole board


@app.get('/api/stop')
def stop_preview(project: str | None = None) -> dict[str, Any]:
    """How many sessions Stop all would touch, for the project and for the whole board, and what is paused."""
    run = runner()
    return {'board': run.affected(None), 'project': run.affected(project) if project is not None else None}


@app.post('/api/stop')
def stop_all(body: StopAll) -> dict[str, Any]:
    """Stop the running sessions (with their processes) and pause the queue, of one project or the whole board."""
    out = runner().stop_all(body.project)
    return {'stopped': [run_view(r) for r in out['stopped']], 'queued': len(out['queued']), 'paused': out['paused']}


@app.post('/api/resume')
def resume_queue(body: StopAll) -> dict[str, Any]:
    """Let the queue start sessions again; interrupted sessions are not restarted."""
    return {'paused': runner().resume(body.project)}


@app.post('/api/runs/{run_id}/cancel')
def cancel_run(run_id: int) -> dict[str, Any]:
    return run_view(runner().cancel(run_id))


@app.post('/api/prioritize', status_code=201)
def prioritize(body: Prioritize) -> dict[str, Any]:
    if not board.settings()['features']['prioritize']:
        raise HTTPException(400, tr('prioritization is turned off in the settings'))
    return run_view(runner().queue_prioritize(body.project, body.column, body.extra))


@app.post('/api/tasks/{task_id}/job', status_code=201)
def start_job(task_id: int) -> dict[str, Any]:
    return run_view(runner().start_job(task_id))


class Setup(BaseModel):
    mode: str
    prioritize: bool = True
    review: bool = False
    rework: bool = False
    work: bool = False
    model: str | None = None
    agent: str | None = None  # claude | codex | kimi
    sessions: str | None = None  # background | terminal
    terminal: str | None = None  # auto | terminal | iterm | warp | ghostty | a path | a command with {cmd}
    project: str | None = None  # the columns for this project only; None = the board columns
    all_projects: bool = False  # the board columns for every project
    commands: dict[str, str] | None = None  # how to start each CLI, e.g. what an alias runs


class PermissionsQuery(BaseModel):
    project: str | None = None  # its agent and session overrides, its columns; None = the board
    agent: dict[str, Any] | None = None  # unsaved agent settings from the Settings dialog
    features: dict[str, Any] | None = None
    columns: list[dict[str, Any]] | None = None


@app.post('/api/permissions')
def agent_permissions(body: PermissionsQuery) -> dict[str, Any]:
    """What each job's session may read, change and send, for the settings as saved or as being edited."""
    settings = board.settings()
    if body.agent is not None:
        settings['agent'] = normalize_agent(deep_merge(settings['agent'], body.agent))
    if body.features is not None:
        settings['features'] = cast(Features, deep_merge(settings['features'], body.features))
    project = board.project_settings(body.project) if body.project else None
    columns = body.columns if body.columns is not None else board.columns(body.project)
    return {
        'jobs': permissions.project_profiles(
            settings, project, columns, task_clis=board.task_clis(body.project or None)
        ),
        'tokens': sorted(k for k in permissions.REVIEW_TOKENS if os.environ.get(k)),
    }


@app.get('/api/agents/check')
def agent_check(cli: str, command: str = '') -> dict[str, Any]:
    """Whether a command for an agent CLI can be started, before the human saves it."""
    if cli not in CLIS:
        raise ValueError(tr('cli must be one of {values}', values=', '.join(CLIS)))
    argv = agents.command(cli, command)
    path = shutil.which(argv[0])
    return {'available': path is not None, 'path': path or '', 'program': argv[0]}


@app.get('/api/setup/preview')
def setup_preview(mode: str, review: bool = False, rework: bool = False, work: bool = False) -> list[dict[str, Any]]:
    """Columns the onboarding answers would produce, with titles, to draw the preview."""
    if mode not in MODES:
        raise HTTPException(400, tr('mode must be one of {values}', values=', '.join(MODES)))
    cols = preset(mode, review=review, rework=rework, work=work)
    return labelled(cols)


@app.post('/api/setup')
def setup(body: Setup) -> Settings:
    data = body.model_dump()
    cli, commands = data.pop('agent'), data.pop('commands')
    if commands is not None:
        board.update_settings({'agent': {'commands': commands}})
    if cli:
        board.update_settings({'agent': {'cli': cli}})
    return board.setup(**data)
