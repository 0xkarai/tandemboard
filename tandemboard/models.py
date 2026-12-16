"""Shapes of the data the board passes around: tasks, agent runs, columns and settings.

They are plain dicts at run time (rows read from SQLite, JSON for the web board); these types only describe them, so
mypy catches a misspelled key or a wrong value before the code runs.
"""

from typing import Literal, NotRequired, TypedDict


class Column(TypedDict):
    """A board column; see workflow.py for what each field means."""

    id: str
    label: str
    role: str
    next: str
    job: str
    on_changes: str
    on_fail: str
    instructions: str
    access: str
    agent: str  # '' = the project's or the board's agent


ColumnLink = Literal['next', 'on_changes', 'on_fail']


class Features(TypedDict):
    prioritize: bool
    agent_jobs: bool


class AgentSettings(TypedDict):
    cli: str
    model: str
    permission_mode: str
    max_parallel: int
    max_rounds: int
    max_budget_usd: float
    work_only_agent_tasks: bool
    models: dict[str, str]
    max_turns: int
    sessions: str
    terminal: str
    commands: dict[str, str]
    accepted_gaps: list[str]  # limits the agent CLI cannot enforce that the human allowed anyway (permissions.py)


class Settings(TypedDict):
    """Board settings (`Board.settings`)."""

    onboarded: bool
    columns: list[Column]
    features: Features
    agent: AgentSettings


class ProjectSettings(TypedDict):
    """Per-project settings (`Board.project_settings`); '' means the board's choice."""

    key: str
    cli: str
    sessions: str
    model: str
    allowed_tools: list[str]
    rules: dict[str, str]  # per job: work, review, rework, prioritize


class PauseState(TypedDict):
    """Whose queue Stop all paused (`Board.pause_state`): the whole board, these projects, since when ('' if none)."""

    board: bool
    projects: list[str]
    at: str


class InboxItem(TypedDict):
    kind: str
    since: str
    note: str


class Task(TypedDict):
    """A task row with its badges and reference (`Board.get_task`, `Board.list_tasks`)."""

    id: int
    num: int
    title: str
    description: str
    notes: str
    status: str
    project: str
    component: str
    assignee: str
    cli: str  # agent CLI for its sessions, "" = the project's or the board's agent
    epic_id: int | None
    mr_url: str
    hidden: int
    rank: float | None
    rank_note: str
    created_at: str
    updated_at: str
    tags: list[str]
    key: str
    ref: str
    # only in `Board.list_tasks`
    comments: NotRequired[int]
    artifacts: NotRequired[int]
    cover_id: NotRequired[int | None]
    last_event_id: NotRequired[int | None]
    last_actor: NotRequired[str | None]
    inbox: NotRequired[InboxItem]


class Run(TypedDict):
    """An agent session (a row of `runs`)."""

    id: int
    kind: str
    status: str
    task_id: int | None
    project: str
    component: str
    column_id: str
    session_id: str
    cwd: str
    model: str
    extra: str
    prompt: str
    log_path: str
    pid: int | None
    pid_started: str
    exit_code: int | None
    result: str
    cost_usd: float | None
    trigger_event_id: int | None
    cli: str
    mode: str
    dismissed: int
    created_at: str
    started_at: str | None
    finished_at: str | None
