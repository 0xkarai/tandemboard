"""Board storage: SQLite plus a directory with artifact files.

Both the web server and the CLI use it directly, so the agent does not need a running server.
"""

import json
import mimetypes
import re
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from tandemboard.config import home
from tandemboard.i18n import tr
from tandemboard.models import Column, InboxItem, PauseState, ProjectSettings, Run, Settings, Task
from tandemboard.workflow import (
    CLIS,
    DEFAULT_LABELS,
    DEFAULT_SETTINGS,
    SESSIONS,
    auto_moves,
    deep_merge,
    needs_human,
    normalize_agent,
    normalize_columns,
    preset,
)

STATUS_LABELS = DEFAULT_LABELS  # built-in column titles; columns themselves are configurable (see workflow.py)
RUN_KINDS = ('prioritize', 'work', 'review', 'rework', 'custom')
RUN_STATES = ('queued', 'running', 'done', 'failed', 'cancelled', 'interrupted')  # interrupted: by Stop all
ACTORS = ('human', 'agent')
ASSIGNEES = ('', 'human', 'agent')
EDITABLE = (
    'title',
    'description',
    'notes',
    'project',
    'component',
    'assignee',
    'epic_id',
    'mr_url',
    'hidden',
    'cli',
)
TAG_SEP = '\x1f'
PAUSE_KEY = 'pause'  # settings key of the paused queue, see Board.set_paused
EPIC_STATUSES = ['open', 'closed']
EPIC_STATUS_LABELS = {'open': 'Open', 'closed': 'Closed'}
EPIC_EDITABLE = ('title', 'description', 'notes', 'project', 'status', 'tasks_hidden')

SCHEMA = """
CREATE TABLE IF NOT EXISTS epics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open',
    project     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'todo',
    project     TEXT NOT NULL DEFAULT '',
    assignee    TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,          -- created | status | comment | artifact | edit
    actor      TEXT NOT NULL,          -- human | agent
    author     TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    data       TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id, id);
CREATE TABLE IF NOT EXISTS artifacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,          -- file | link | text
    name       TEXT NOT NULL,
    path       TEXT,
    url        TEXT,
    content    TEXT,
    mime       TEXT,
    size       INTEGER,
    actor      TEXT NOT NULL,
    author     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# ---------- schema versions ----------
# The database keeps its schema version in PRAGMA user_version. MIGRATIONS[n - 1] takes a board from version n - 1
# to n; Board() applies the missing ones in order, inside one transaction, and then only reads the version.
# To change the schema, append a function: never edit one that has shipped, users' boards have already run it.


def _v1_baseline(conn: sqlite3.Connection) -> None:
    """The schema of 0.1.0. Boards made before versioning (user_version 0) can be at any earlier state of it, so every
    step checks what is already there: fresh and old boards both end up with the same tables."""
    for statement in SCHEMA.split(';'):  # not executescript(): it would commit the open transaction
        conn.execute(statement)
    # columns added during 0.1.0 development: (table, column, definition)
    for table, col, ddl in (
        ('tasks', 'epic_id', 'INTEGER REFERENCES epics(id) ON DELETE SET NULL'),
        ('tasks', 'notes', "TEXT NOT NULL DEFAULT ''"),  # agent notes
        ('epics', 'notes', "TEXT NOT NULL DEFAULT ''"),
        ('tasks', 'mr_url', "TEXT NOT NULL DEFAULT ''"),  # merge request link
        ('tasks', 'hidden', 'INTEGER NOT NULL DEFAULT 0'),  # 1 = not shown on the board
        ('tasks', 'component', "TEXT NOT NULL DEFAULT ''"),  # part of the project: backend, frontend, …
        ('tasks', 'rank', 'REAL'),  # order inside a column, NULL = after ranked tasks
        ('tasks', 'rank_note', "TEXT NOT NULL DEFAULT ''"),  # why the task has this place
        ('epics', 'tasks_hidden', 'INTEGER NOT NULL DEFAULT 0'),  # 1 = new tasks of the epic are hidden
        ('tasks', 'num', 'INTEGER'),  # number inside the project: KEY-num
        ('epics', 'num', 'INTEGER'),  # epic number inside the project: KEY-Enum
    ):
        _add_column(conn, table, col, ddl)
    conn.execute('CREATE INDEX IF NOT EXISTS tasks_epic ON tasks(epic_id)')
    # last number given out per project and table: numbers only go up, a deleted or moved one is not reused
    conn.execute(
        'CREATE TABLE IF NOT EXISTS counters ('
        ' project TEXT NOT NULL, kind TEXT NOT NULL, last INTEGER NOT NULL, PRIMARY KEY (project, kind))'
    )
    for table in ('tasks', 'epics'):
        # rows without a number (older boards) or with a number already taken get the next free one
        conn.execute(
            f'UPDATE {table} SET num = NULL WHERE EXISTS (SELECT 1 FROM {table} o '
            f'WHERE o.project = {table}.project AND o.num = {table}.num AND o.id < {table}.id)'
        )
        # numbering written out here, not Board._next_num: a shipped migration must not change with the helpers
        rows = conn.execute(f'SELECT id, project FROM {table} WHERE num IS NULL ORDER BY id').fetchall()
        for r in rows:
            last = conn.execute(
                f'SELECT MAX(COALESCE((SELECT last FROM counters WHERE project = ? AND kind = ?), 0), '
                f'COALESCE((SELECT MAX(num) FROM {table} WHERE project = ?), 0))',
                (r[1], table, r[1]),
            ).fetchone()[0]
            conn.execute(
                'INSERT INTO counters (project, kind, last) VALUES (?, ?, ?) '
                'ON CONFLICT (project, kind) DO UPDATE SET last = MAX(last, excluded.last)',
                (r[1], table, last + 1),
            )
            conn.execute(f'UPDATE {table} SET num = ? WHERE id = ?', (last + 1, r[0]))
        conn.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS {table}_num ON {table}(project, num)')
    conn.execute(
        'CREATE TABLE IF NOT EXISTS task_tags ('
        ' task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,'
        ' tag TEXT NOT NULL,'
        ' PRIMARY KEY (task_id, tag))'
    )
    conn.execute(
        'CREATE TABLE IF NOT EXISTS project_dirs ( path TEXT PRIMARY KEY, project TEXT NOT NULL, created_at TEXT NOT NULL)'
    )
    conn.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    conn.execute(
        'CREATE TABLE IF NOT EXISTS runs ('
        ' id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, status TEXT NOT NULL,'
        " task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE, project TEXT NOT NULL DEFAULT '',"
        " component TEXT NOT NULL DEFAULT '', column_id TEXT NOT NULL DEFAULT '',"
        " session_id TEXT NOT NULL DEFAULT '', cwd TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',"
        " extra TEXT NOT NULL DEFAULT '', prompt TEXT NOT NULL DEFAULT '', log_path TEXT NOT NULL DEFAULT '',"
        " pid INTEGER, exit_code INTEGER, result TEXT NOT NULL DEFAULT '', cost_usd REAL,"
        ' trigger_event_id INTEGER, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT)'
    )
    conn.execute('CREATE INDEX IF NOT EXISTS runs_task ON runs(task_id, id)')
    for table, col, ddl in (
        ('runs', 'cli', "TEXT NOT NULL DEFAULT 'claude'"),
        ('runs', 'dismissed', 'INTEGER NOT NULL DEFAULT 0'),  # cleared from the agents tray
        ('runs', 'mode', "TEXT NOT NULL DEFAULT 'background'"),  # or terminal
        ('runs', 'pid_started', "TEXT NOT NULL DEFAULT ''"),  # see proc.start_time
        ('project_dirs', 'component', "TEXT NOT NULL DEFAULT ''"),
    ):
        _add_column(conn, table, col, ddl)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS epic_tags ('
        ' epic_id INTEGER NOT NULL REFERENCES epics(id) ON DELETE CASCADE,'
        ' tag TEXT NOT NULL,'
        ' PRIMARY KEY (epic_id, tag))'
    )
    _v1_save_keys(conn)


def _v1_save_keys(conn: sqlite3.Connection) -> None:
    """Projects with tasks or epics but no saved key get one (boards made before project keys): the default key, or
    TAN2, TAN3… if another project already has it. Inside the update, so it is done once and for good."""
    stored = {
        r[0].removeprefix('project:'): json.loads(r[1])
        for r in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'project:%'")
    }
    known = conn.execute(
        "SELECT project FROM tasks WHERE project != '' UNION SELECT project FROM epics WHERE project != '' "
        'UNION SELECT project FROM project_dirs'
    )
    keys = {r[0]: stored.get(r[0], {}).get('key') or default_key(r[0]) for r in known}
    used = conn.execute(
        "SELECT project FROM tasks WHERE project != '' UNION SELECT project FROM epics WHERE project != '' ORDER BY 1"
    ).fetchall()
    for (name,) in used:
        if stored.get(name, {}).get('key'):
            continue
        taken = {k for p, k in keys.items() if p != name}
        base = default_key(name)
        keys[name] = next(k for k in (base, *(f'{base}{i}' for i in range(2, 1000))) if k not in taken)
        conn.execute(
            'INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value',
            (f'project:{name}', json.dumps({**stored.get(name, {}), 'key': keys[name]}, ensure_ascii=False)),
        )


def _add_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    if col not in {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}:
        conn.execute(f'ALTER TABLE {table} ADD COLUMN {col} {ddl}')


def _v2_task_cli(conn: sqlite3.Connection) -> None:
    """Each task can name the agent CLI its sessions run in ('' = the project's or the board's agent)."""
    _add_column(conn, 'tasks', 'cli', "TEXT NOT NULL DEFAULT ''")


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_v1_baseline, _v2_task_cli]
SCHEMA_VERSION = len(MIGRATIONS)


class SchemaTooNewError(ValueError):
    """The board was written by a newer tandemboard: this one does not know its schema and must not touch it."""


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute('PRAGMA user_version').fetchone()[0])


def migrate(db_path: Path) -> bool:
    """Brings the database at db_path to SCHEMA_VERSION; True when it had to be updated (or was just created).

    A current board costs a single PRAGMA read. The updates run in one write transaction: if one fails, the board stays
    at its old version, and a process that waited for the lock sees the version the other one wrote.
    """
    conn = sqlite3.connect(db_path, timeout=15, isolation_level=None)  # autocommit: the transaction below is explicit
    conn.row_factory = sqlite3.Row
    try:
        found = schema_version(conn)
        if found == SCHEMA_VERSION:
            return False
        _check_not_newer(db_path, found)
        conn.execute('PRAGMA journal_mode=WAL')  # stays set in the file; cannot be changed inside a transaction
        conn.execute('BEGIN IMMEDIATE')
        try:
            found = schema_version(conn)
            _check_not_newer(db_path, found)
            for version in range(found + 1, SCHEMA_VERSION + 1):
                MIGRATIONS[version - 1](conn)
                conn.execute(f'PRAGMA user_version = {version}')
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:  # SQLite rolls back by itself on some errors (disk full, I/O)
                conn.execute('ROLLBACK')
            raise
        return found < SCHEMA_VERSION
    finally:
        conn.close()


def _check_not_newer(db_path: Path, found: int) -> None:
    if found > SCHEMA_VERSION:
        raise SchemaTooNewError(
            tr(
                '{path} is from a newer tandemboard (schema {found} > {known}): update it',
                path=db_path,
                found=found,
                known=SCHEMA_VERSION,
            )
        )


class NotFoundError(LookupError):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[^\w.\-]+', '_', Path(name).name, flags=re.UNICODE).strip('._')
    return cleaned[:120] or 'file'


def guess_mime(name: str) -> str:
    mime, _ = mimetypes.guess_type(name)
    if mime:
        return mime
    if Path(name).suffix.lower() in {'.md', '.log', '.txt', '.diff', '.patch', '.tsv', '.yaml', '.yml', '.toml'}:
        return 'text/plain'
    return 'application/octet-stream'


def default_key(name: str) -> str:
    """Project key made from its name, like in Jira: tandemboard -> TAN, my-cool-app -> MCA, BackendApi -> BA."""
    words = [w for w in re.split(r'[\W_]+|(?<=[a-z])(?=[A-Z])', name) if w and not w[0].isdigit()]
    # a key starts with a letter (2fa-service -> SER, 3d -> P), the same rule as for keys set by hand
    key = ''.join(w[0] for w in words)[:6] if len(words) > 1 else re.sub(r'^[\W\d_]+', '', ''.join(words))[:3]
    return key.upper() or 'P'


class Board:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or home()
        self.files = self.root / 'artifacts'
        self.files.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / 'board.db'
        migrate(self.db_path)

    @contextmanager
    def _tx(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """immediate=True takes the write lock at once: for writes that first read the next number."""
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            with conn:
                if immediate:
                    conn.execute('BEGIN IMMEDIATE')
                yield conn
        finally:
            conn.close()

    # ---------- project keys and numbers ----------

    @staticmethod
    def _last_num(conn: sqlite3.Connection, table: str, project: str) -> int:
        """Highest number ever given out in the project: the counter, or the highest one in use if that is more."""
        row = conn.execute(
            f'SELECT MAX(COALESCE((SELECT last FROM counters WHERE project = ? AND kind = ?), 0), '
            f'COALESCE((SELECT MAX(num) FROM {table} WHERE project = ?), 0))',
            (project, table, project),
        ).fetchone()
        return int(row[0])

    @staticmethod
    def _set_last_num(conn: sqlite3.Connection, table: str, project: str, last: int) -> None:
        conn.execute(
            'INSERT INTO counters (project, kind, last) VALUES (?, ?, ?) '
            'ON CONFLICT (project, kind) DO UPDATE SET last = MAX(last, excluded.last)',
            (project, table, last),
        )

    @classmethod
    def _next_num(cls, conn: sqlite3.Connection, table: str, project: str) -> int:
        """Takes the next number of the project; call inside an immediate transaction."""
        num = cls._last_num(conn, table, project) + 1
        cls._set_last_num(conn, table, project, num)
        return num

    def project_keys(self) -> dict[str, str]:
        """Key of every known project: the one set in its settings, otherwise made from the name."""
        with self._tx() as conn:
            stored = {
                r['key'].removeprefix('project:'): json.loads(r['value']).get('key') or ''
                for r in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'project:%'")
            }
        return {name: stored.get(name) or default_key(name) for name in self.projects()}

    def project_key(self, name: str) -> str:
        return (self.project_settings(name).get('key') or default_key(name)) if name else ''

    def _free_key(self, name: str) -> str:
        """The default key of the project, or TAN2, TAN3… if another project already has it."""
        taken = {k for p, k in self.project_keys().items() if p != name}
        base = default_key(name)
        return next(k for k in (base, *(f'{base}{i}' for i in range(2, 1000))) if k not in taken)

    def ensure_key(self, name: str) -> str:
        """Saves the project key on first use so it stays the same and differs from other projects' keys."""
        if not name or self.project_settings(name).get('key'):
            return self.project_key(name)
        key = self._free_key(name)
        self._set_setting(f'project:{name}', {**self.project_settings(name), 'key': key})
        return key

    def _with_ref(self, rows: list[dict[str, Any]], epics: bool = False, keys: dict[str, str] | None = None) -> None:
        """Adds key and ref (TAN-12, TAN-E3; #55 and E-3 for rows without a project) to tasks or epics."""
        keys = self.project_keys() if keys is None else keys
        for r in rows:
            key = keys.get(r['project']) or self.project_key(r['project'])
            r['key'] = key
            if epics:
                r['ref'] = f'{key}-E{r["num"]}' if key else f'E-{r["id"]}'
            else:
                r['ref'] = f'{key}-{r["num"]}' if key else f'#{r["id"]}'

    def resolve(self, raw: str | int, epic: bool = False) -> int:
        """Board id from what a person types: 55, #55, TAN-12 (tasks); 3, E-3, E3, TAN-E3 (epics)."""
        text = str(raw).strip()
        what = tr('epic') if epic else tr('task')
        plain = re.fullmatch(r'(?i)e-?(\d+)' if epic else r'#(\d+)', text) or re.fullmatch(r'(\d+)', text)
        if plain:
            return int(plain[1])
        m = re.fullmatch(r'(?i)(.+?)-(e)?(\d+)', text)
        if not m or bool(m[2]) != epic:
            raise ValueError(tr('not a {what} number: {raw!r}', what=what, raw=text))
        projects = [p for p, k in self.project_keys().items() if k.lower() == m[1].lower()]
        if len(projects) > 1:
            raise ValueError(tr('key {key} is used by several projects: {names}', key=m[1], names=', '.join(projects)))
        row = None
        if projects:
            with self._tx() as conn:
                row = conn.execute(
                    f'SELECT id FROM {"epics" if epic else "tasks"} WHERE project = ? AND num = ?',
                    (projects[0], int(m[3])),
                ).fetchone()
        if row is None:
            raise NotFoundError(tr('{what} {ref} not found', what=what, ref=text.upper()))
        return int(row[0])

    # ---------- reading ----------

    def list_tasks(
        self,
        project: str | None = None,
        status: str | None = None,
        epic_id: int | None = None,
        tag: str | None = None,
        component: str | None = None,
        inbox: bool = False,
    ) -> list[Task]:
        where: list[str] = []
        params: list[Any] = []
        if epic_id is not None:
            where.append('t.epic_id IS NULL' if epic_id == 0 else 't.epic_id = ?')
            if epic_id:
                params.append(epic_id)
        if project is not None:
            where.append('t.project = ?')
            params.append(project)
        if component is not None:
            where.append('t.component = ?')
            params.append(component)
        if status:
            where.append('t.status = ?')
            params.append(status)
        sql = f"""
            SELECT t.*,
              (SELECT COUNT(*) FROM events e WHERE e.task_id = t.id AND e.kind = 'comment') AS comments,
              COALESCE(a.artifacts, 0) AS artifacts, a.cover_id,
              (SELECT MAX(e.id) FROM events e WHERE e.task_id = t.id) AS last_event_id,
              (SELECT e.actor FROM events e WHERE e.task_id = t.id ORDER BY e.id DESC LIMIT 1) AS last_actor,
              (SELECT group_concat(tag, char(31)) FROM (SELECT tag FROM task_tags g WHERE g.task_id = t.id ORDER BY tag))
                AS tags
            FROM tasks t
            LEFT JOIN (
              SELECT task_id, COUNT(*) AS artifacts,
                     MAX(CASE WHEN kind = 'file' AND mime LIKE 'image/%' THEN id END) AS cover_id
              FROM artifacts GROUP BY task_id
            ) a ON a.task_id = t.id
            {'WHERE ' + ' AND '.join(where) if where else ''}
            ORDER BY t.rank IS NULL, t.rank, t.updated_at DESC, t.id DESC
        """
        with self._tx() as conn:
            rows = [dict(r) for r in conn.execute(sql, params)]
        for r in rows:
            r['tags'] = r['tags'].split(TAG_SEP) if r['tags'] else []
        self._with_ref(rows)
        if tag:
            rows = [r for r in rows if tag.lower() in {x.lower() for x in r['tags']}]
        tasks = cast(list[Task], rows)
        if inbox:
            self._add_inbox(tasks)
        return tasks

    def _add_inbox(self, tasks: list[Task]) -> None:
        """Annotate the board snapshot without reading full task histories or changing notification cursors."""
        default = self.columns()
        projects = self.project_columns()
        with self._tx() as conn:
            for task in tasks:
                if task['hidden']:
                    continue
                cols = projects.get(task['project'], default)
                column = next((c for c in cols if c['id'] == task['status']), None)
                if not column or column['role'] == 'done':
                    continue
                if not needs_human(column) and task['assignee'] != 'human':
                    continue
                item = self._inbox_item(conn, task, column)
                if item:
                    task['inbox'] = item

    @staticmethod
    def _inbox_item(conn: sqlite3.Connection, task: Task, column: Column) -> InboxItem | None:
        # Walk the events_task index back to this handover, bounded by the snapshot's last event.
        events = conn.execute(
            """SELECT kind, actor, body, data, created_at FROM events
               WHERE task_id = ? AND id <= ? AND kind IN ('status', 'edit', 'comment', 'created', 'run')
               ORDER BY id DESC""",
            (task['id'], task['last_event_id']),
        )
        assignment = None
        move = None
        comment = ''
        requested_changes = None
        rework_started = False
        for event in events:
            if event['kind'] == 'comment':
                if event['actor'] == 'agent' and not comment:
                    comment = event['body'].strip()
                continue
            data = json.loads(event['data'])
            if event['kind'] == 'run':
                if data.get('job') == 'rework':
                    rework_started = True
                continue
            if event['kind'] == 'edit' and 'status' not in data:
                if move is None and data.get('assignee') == 'human' and assignment is None:
                    assignment = event
                continue
            if move is not None:
                # A round limit hands the verdict straight back, before another rework run.
                if data.get('verdict') == 'changes' and move['actor'] == 'agent':
                    requested_changes = event
                break
            move = event
            if (
                column['role'] == 'rework'
                and data.get('verdict') == 'changes'
                and assignment
                and assignment['actor'] == 'agent'
            ):
                requested_changes = move
            if event['kind'] == 'created' or column['role'] != 'waiting':
                break

        if move is None:
            return None
        if needs_human(column):
            since = move['created_at']
            kind = 'review' if column['role'] == 'review' else 'blocked'
            note = move['body'].strip() or comment
        else:
            # An assignment in an earlier step is stale. An automated review only needs
            # attention if the agent explicitly handed it back in this step.
            if column['role'] == 'review' and (not assignment or assignment['actor'] != 'agent'):
                return None
            if not assignment and move['kind'] != 'created':
                return None
            since = (assignment or move)['created_at']
            kind = 'assigned'
            note = comment or move['body'].strip()
        if requested_changes and not rework_started:
            kind = 'dispute'
            finding = requested_changes['body'].strip()
            if finding and finding != note:
                note = f'{note}\n{finding}'.strip()
        elif kind in ('blocked', 'assigned') and re.search(r'[?？](?:\s|$)', note):
            kind = 'question'
        return {'kind': kind, 'since': since, 'note': note[:500]}

    def task_clis(self, project: str | None = None) -> list[str]:
        """Agent CLIs single tasks of a project (every project when `None`) picked over the default."""
        sql = "SELECT DISTINCT cli FROM tasks WHERE cli != ''" + (' AND project = ?' if project is not None else '')
        with self._tx() as conn:
            return sorted(r[0] for r in conn.execute(sql, () if project is None else (project,)))

    def get_task(self, task_id: int) -> Task:
        with self._tx() as conn:
            row = conn.execute('SELECT * FROM tasks WHERE id = ?', (task_id,)).fetchone()
            tags = [r[0] for r in conn.execute('SELECT tag FROM task_tags WHERE task_id = ? ORDER BY tag', (task_id,))]
        if row is None:
            raise NotFoundError(tr('task #{id} not found', id=task_id))
        task = dict(row, tags=tags)
        self._with_ref([task], keys={})
        return cast(Task, task)

    def detail(self, task_id: int) -> dict[str, Any]:
        task = self.get_task(task_id)
        with self._tx() as conn:
            events = [dict(r) for r in conn.execute('SELECT * FROM events WHERE task_id = ? ORDER BY id', (task_id,))]
            arts = [
                dict(r)
                for r in conn.execute(
                    'SELECT id, task_id, kind, name, url, mime, size, actor, author, created_at '
                    'FROM artifacts WHERE task_id = ? ORDER BY id',
                    (task_id,),
                )
            ]
        for e in events:
            e['data'] = json.loads(e['data'] or '{}')
        return {'task': task, 'events': events, 'artifacts': arts}

    def tags(self) -> list[dict[str, Any]]:
        """All badges with how many tasks (count) and epics carry them."""
        with self._tx() as conn:
            rows = conn.execute(
                'SELECT tag, SUM(t) AS tasks, SUM(e) AS epics FROM ('
                ' SELECT tag, 1 AS t, 0 AS e FROM task_tags UNION ALL SELECT tag, 0, 1 FROM epic_tags'
                ') GROUP BY tag ORDER BY tag COLLATE NOCASE'
            )
            return [{'name': r['tag'], 'count': r['tasks'], 'epics': r['epics']} for r in rows]

    @staticmethod
    def _tags_by(conn: sqlite3.Connection, table: str, key: str) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for r in conn.execute(f'SELECT {key}, tag FROM {table} ORDER BY tag COLLATE NOCASE'):
            out.setdefault(r[0], []).append(r[1])
        return out

    def _canon_tags(self, conn: sqlite3.Connection, raw: list[str]) -> list[str]:
        """Cleans names and reuses the existing spelling (api → API if API already exists)."""
        known = {
            r[0].lower(): r[0]
            for r in conn.execute('SELECT DISTINCT tag FROM task_tags UNION SELECT DISTINCT tag FROM epic_tags')
        }
        out: list[str] = []
        for item in raw:
            name = ' '.join(str(item).replace(',', ' ').split())[:32]
            if not name:
                continue
            name = known.get(name.lower(), name)
            if name.lower() not in {x.lower() for x in out}:
                out.append(name)
        return out

    def set_tags(
        self, task_id: int, actor: str, author: str, add: list[str] | None = None, remove: list[str] | None = None
    ) -> Task:
        self._check_actor(actor)
        task = self.get_task(task_id)
        have = {t.lower(): t for t in task['tags']}
        with self._tx() as conn:
            added = [t for t in self._canon_tags(conn, add or []) if t.lower() not in have]
            removed = [have[t.lower()] for t in self._canon_tags(conn, remove or []) if t.lower() in have]
            if not added and not removed:
                return task
            conn.executemany(
                'INSERT OR IGNORE INTO task_tags (task_id, tag) VALUES (?, ?)', [(task_id, t) for t in added]
            )
            conn.executemany('DELETE FROM task_tags WHERE task_id = ? AND tag = ?', [(task_id, t) for t in removed])
            data = {'fields': ['tags'], 'tags_added': added, 'tags_removed': removed}
            self._event(conn, task_id, 'edit', actor, author, data=data)
        return self.get_task(task_id)

    def projects(self) -> list[str]:
        """Every known project name: from tasks, epics and linked directories."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT project FROM tasks WHERE project != '' UNION SELECT project FROM epics WHERE project != '' "
                'UNION SELECT project FROM project_dirs ORDER BY 1 COLLATE NOCASE'
            )
            return [r[0] for r in rows]

    def projects_overview(self) -> list[dict[str, Any]]:
        """Per project: task counts by status, open epics, hidden tasks, linked directories, last activity.

        Tasks without a project are reported under the name ''.
        """
        out: dict[str, dict[str, Any]] = {}
        own = self.project_columns()
        board = self.columns()

        def cols(name: str) -> list[Column]:
            return own.get(name) or board

        def done(name: str) -> set[str]:
            return {c['id'] for c in cols(name) if c['role'] == 'done'}

        def entry(name: str) -> dict[str, Any]:
            return out.setdefault(
                name,
                {
                    'name': name,
                    'counts': dict.fromkeys((c['id'] for c in cols(name)), 0),
                    'own_columns': name in own,
                    'total': 0,
                    'open': 0,
                    'hidden': 0,
                    'epics': 0,
                    'dirs': [],
                    'links': [],
                    'components': [],
                    'updated_at': '',
                },
            )

        with self._tx() as conn:
            for r in conn.execute(
                'SELECT project, status, hidden, COUNT(*) AS n, MAX(updated_at) AS ts FROM tasks '
                'GROUP BY project, status, hidden'
            ):
                e = entry(r['project'])
                e['counts'][r['status']] = e['counts'].get(r['status'], 0) + r['n']
                e['total'] += r['n']
                e['open'] += r['n'] if r['status'] not in done(r['project']) else 0
                e['hidden'] += r['n'] if r['hidden'] else 0
                e['updated_at'] = max(e['updated_at'], r['ts'])
            for r in conn.execute(
                "SELECT project, COUNT(*) AS n, MAX(updated_at) AS ts FROM epics WHERE status = 'open' GROUP BY project"
            ):
                e = entry(r['project'])
                e['epics'] = r['n']
                e['updated_at'] = max(e['updated_at'], r['ts'])
            parts: dict[tuple[str, str], dict[str, Any]] = {}

            def part(project: str, name: str) -> dict[str, Any]:
                if (project, name) not in parts:
                    parts[project, name] = {
                        'name': name,
                        'counts': dict.fromkeys((c['id'] for c in cols(project)), 0),
                        'open': 0,
                        'dirs': [],
                    }
                    entry(project)['components'].append(parts[project, name])
                return parts[project, name]

            for r in conn.execute('SELECT path, project, component FROM project_dirs ORDER BY path'):
                e = entry(r['project'])
                e['dirs'].append(r['path'])
                e['links'].append({'path': r['path'], 'component': r['component']})
                if r['component']:
                    part(r['project'], r['component'])['dirs'].append(r['path'])
            for r in conn.execute(
                "SELECT project, component, status, COUNT(*) AS n FROM tasks WHERE component != '' "
                'GROUP BY project, component, status'
            ):
                c = part(r['project'], r['component'])
                c['counts'][r['status']] = c['counts'].get(r['status'], 0) + r['n']
                c['open'] += r['n'] if r['status'] not in done(r['project']) else 0
            settings = {
                row['key'].removeprefix('project:'): json.loads(row['value'])
                for row in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'project:%'")
            }
        for name, e in out.items():
            e['components'].sort(key=lambda c: c['name'].lower())
            project = settings.get(name, {})
            e['key'] = (project.get('key') or default_key(name)) if name else ''
            e['cli'] = project.get('cli', '')
        recent = sorted(out.values(), key=lambda e: e['updated_at'], reverse=True)
        return [e for e in recent if e['name']] + [e for e in recent if not e['name']]

    # ---------- directories linked to projects ----------

    def link_dir(self, path: str, project: str, component: str = '') -> None:
        """Links a directory to a project; several directories can share a project, each as its own component."""
        project = project.strip()
        if not project:
            raise ValueError(tr('empty project name'))
        with self._tx() as conn:
            conn.execute(
                'INSERT INTO project_dirs (path, project, component, created_at) VALUES (?, ?, ?, ?) '
                'ON CONFLICT(path) DO UPDATE SET project = excluded.project, component = excluded.component',
                (path, project, component.strip(), now()),
            )

    def unlink_dir(self, path: str) -> bool:
        with self._tx() as conn:
            return conn.execute('DELETE FROM project_dirs WHERE path = ?', (path,)).rowcount > 0

    def project_dirs(self) -> list[dict[str, str]]:
        with self._tx() as conn:
            return [dict(r) for r in conn.execute('SELECT path, project, component FROM project_dirs ORDER BY path')]

    def project_for_paths(self, paths: list[Path]) -> dict[str, str] | None:
        """The link (path, project, component) whose directory is the closest parent of any of the paths."""
        best: tuple[int, dict[str, str]] | None = None
        for path in paths:
            for link in self.project_dirs():
                linked = Path(link['path'])
                if (path == linked or linked in path.parents) and (best is None or len(linked.parts) > best[0]):
                    best = (len(linked.parts), link)
        return best[1] if best else None

    def rename_project(self, old: str, new: str) -> int:
        """Renames (or merges into an existing) project everywhere; returns the number of tasks moved."""
        new = new.strip()
        if not new:
            raise ValueError(tr('empty project name'))
        if new == old:
            return 0
        old_settings = self.project_settings(old)
        key = old_settings.get('key')
        own = self.project_columns()
        # the columns go with the project; merging into a project with columns of its own keeps those
        target = own.get(new) or own.get(old) or self.columns()
        with self._tx(immediate=True) as conn:
            for name in (old, new):
                for status in self.statuses(name):
                    to = self._fit_status(status, self.columns(name), target)
                    if to != status:
                        conn.execute(
                            'UPDATE tasks SET status = ?, rank = NULL WHERE project = ? AND status = ?',
                            (to, name, status),
                        )
            if old in own and new not in own:
                self._set_setting(f'columns:{new}', own[old], conn)
            conn.execute('DELETE FROM settings WHERE key = ?', (f'columns:{old}',))
            # merging: the moved ones continue the numbering of the other project, the counters add up
            shifts = {t: self._last_num(conn, t, new) for t in ('tasks', 'epics')}
            for t, shift in shifts.items():
                self._set_last_num(conn, t, new, shift + self._last_num(conn, t, old))
            moved = conn.execute(
                'UPDATE tasks SET project = ?, num = num + ?, updated_at = ? WHERE project = ?',
                (new, shifts['tasks'], now(), old),
            ).rowcount
            conn.execute('UPDATE epics SET project = ?, num = num + ? WHERE project = ?', (new, shifts['epics'], old))
            conn.execute('DELETE FROM counters WHERE project = ?', (old,))
            conn.execute('UPDATE project_dirs SET project = ? WHERE project = ?', (new, old))
            conn.execute('UPDATE runs SET project = ? WHERE project = ?', (new, old))
            pause = self._pause(conn)
            if old in pause['projects']:  # a paused queue stays paused under the new name
                pause['projects'] = sorted({*pause['projects'], new} - {old})
                self._set_setting(PAUSE_KEY, pause, conn)
        if key:
            # the key goes with the project, so a new project with the old name does not get the same key
            self._set_setting(f'project:{old}', {**old_settings, 'key': ''})
            if not self.project_settings(new).get('key'):
                self._set_setting(f'project:{new}', {**self.project_settings(new), 'key': key})  # old refs work
        return moved

    def artifact(self, artifact_id: int) -> dict[str, Any]:
        with self._tx() as conn:
            row = conn.execute('SELECT * FROM artifacts WHERE id = ?', (artifact_id,)).fetchone()
        if row is None:
            raise NotFoundError(tr('artifact @{id} not found', id=artifact_id))
        return dict(row)

    def artifact_path(self, art: dict[str, Any]) -> Path:
        return self.files / str(art['path'])

    # ---------- writing ----------

    def _event(
        self,
        conn: sqlite3.Connection,
        task_id: int,
        kind: str,
        actor: str,
        author: str,
        body: str = '',
        data: dict[str, Any] | None = None,
    ) -> None:
        ts = now()
        conn.execute(
            'INSERT INTO events (task_id, kind, actor, author, body, data, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (task_id, kind, actor, author, body, json.dumps(data or {}, ensure_ascii=False), ts),
        )
        conn.execute('UPDATE tasks SET updated_at = ? WHERE id = ?', (ts, task_id))

    def log_event(
        self, task_id: int, kind: str, actor: str, author: str, body: str = '', data: dict[str, Any] | None = None
    ) -> None:
        self._check_actor(actor)
        with self._tx() as conn:
            self._event(conn, task_id, kind, actor, author, body=body, data=data)

    @staticmethod
    def _check_actor(actor: str) -> None:
        if actor not in ACTORS:
            raise ValueError(tr('actor must be one of {values}', values=ACTORS))

    def create_task(
        self,
        title: str,
        actor: str,
        author: str,
        description: str = '',
        status: str | None = None,
        project: str = '',
        assignee: str = '',
        epic_id: int | None = None,
        notes: str = '',
        tags: list[str] | None = None,
        hidden: bool | None = None,
        component: str = '',
        cli: str = '',
    ) -> Task:
        """hidden=None follows the epic: tasks created in an epic with tasks_hidden stay off the board."""
        self._check_actor(actor)
        epic_id = epic_id or None
        epic = self.get_epic(epic_id) if epic_id is not None else None
        if epic is not None:  # a task in an epic belongs to the epic's project
            project = project.strip() or epic['project']
            self._check_epic_project(epic, project)
        if hidden is None:
            hidden = bool(epic and epic['tasks_hidden'])
        if not title.strip():
            raise ValueError(tr('empty title'))
        status = self.check_status(status or self.default_status(project.strip()), project.strip())
        if actor == 'agent':
            self._check_not_closing(status, project.strip())
        if assignee not in ASSIGNEES:
            raise ValueError(tr('assignee must be one of {values}', values=ASSIGNEES))
        cli = self._check_cli(cli)
        self.ensure_key(project.strip())
        ts = now()
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                'INSERT INTO tasks (title, description, notes, status, project, component, assignee, cli, epic_id, '
                'hidden, num, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    title.strip(),
                    description,
                    notes,
                    status,
                    project.strip(),
                    component.strip(),
                    assignee,
                    cli,
                    epic_id,
                    int(hidden),
                    self._next_num(conn, 'tasks', project.strip()),
                    ts,
                    ts,
                ),
            )
            task_id = int(cur.lastrowid or 0)
            clean = self._canon_tags(conn, tags or [])
            conn.executemany('INSERT INTO task_tags (task_id, tag) VALUES (?, ?)', [(task_id, t) for t in clean])
            data = {'status': status, 'epic_id': epic_id, 'tags': clean, 'hidden': int(hidden), 'component': component}
            if cli:
                data['cli'] = cli
            self._event(conn, task_id, 'created', actor, author, data=data)
        return self.get_task(task_id)

    @staticmethod
    def _check_cli(cli: str) -> str:
        """The agent CLI a task asks for: '' (the project's or the board's agent) or one of CLIS."""
        cli = str(cli or '').strip().lower()
        if cli not in ('', *CLIS):
            raise ValueError(tr('agent must be one of {values}', values=', '.join(CLIS)))
        return cli

    @staticmethod
    def _check_epic_project(epic: dict[str, Any], project: str) -> None:
        """An epic groups the tasks of its own project only."""
        if epic['project'] != project:
            raise ValueError(
                tr(
                    'epic {epic} is in project {epic_project!r}, the task in {project!r}: an epic holds only its own project',
                    epic=epic['ref'],
                    epic_project=epic['project'],
                    project=project,
                )
            )

    def update_task(self, task_id: int, actor: str, author: str, **fields: Any) -> Task:
        """None means "keep as is"; epic_id=0 removes the task from its epic."""
        self._check_actor(actor)
        task = self.get_task(task_id)
        wanted = {k: v for k, v in fields.items() if k in EDITABLE and v is not None}
        if 'hidden' in wanted:
            wanted['hidden'] = int(bool(wanted['hidden']))
        if 'epic_id' in wanted:
            wanted['epic_id'] = int(wanted['epic_id']) or None  # 0 -> no epic
        if 'component' in wanted:
            wanted['component'] = str(wanted['component']).strip()
        if 'project' in wanted:
            wanted['project'] = str(wanted['project']).strip()
        if 'cli' in wanted:
            wanted['cli'] = self._check_cli(wanted['cli'])
        epic_id = wanted.get('epic_id', task['epic_id'])
        if epic_id is not None and ('epic_id' in wanted or wanted.get('project', task['project']) != task['project']):
            self._check_epic_project(self.get_epic(epic_id), wanted.get('project', task['project']))
        current = cast(dict[str, Any], task)
        changes = {k: v for k, v in wanted.items() if v != current[k]}
        if 'title' in changes and not changes['title'].strip():
            raise ValueError(tr('empty title'))
        if changes.get('mr_url') and not re.match(r'^https?://\S+$', changes['mr_url'].strip()):
            raise ValueError(tr('the MR link must start with http:// or https://'))
        if 'mr_url' in changes:
            changes['mr_url'] = changes['mr_url'].strip()
        if 'assignee' in changes and changes['assignee'] not in ASSIGNEES:
            raise ValueError(tr('assignee must be one of {values}', values=ASSIGNEES))
        if not changes:
            return task
        if 'project' in changes:
            self.ensure_key(changes['project'])
            fitted = self.fit_status(task['status'], task['project'], changes['project'])
            if actor == 'agent':
                self._check_not_closing(fitted, changes['project'], task['status'], task['project'])
        with self._tx(immediate='project' in changes) as conn:
            if 'project' in changes:  # the task gets the next number of its new project
                changes['num'] = self._next_num(conn, 'tasks', changes['project'])
                if fitted != task['status']:  # and a column of the new project's flow
                    changes['status'], changes['rank'] = fitted, None
            sets = ', '.join(f'{k} = ?' for k in changes)
            conn.execute(f'UPDATE tasks SET {sets} WHERE id = ?', (*changes.values(), task_id))
            if 'project' in changes:
                # its sessions follow the task: the new project's tray shows them, and a queued one starts
                # in the new project's folder with its settings (an unknown component falls back to the default link)
                conn.execute('UPDATE runs SET project = ? WHERE task_id = ?', (changes['project'], task_id))
            changes.pop('num', None)
            changes.pop('rank', None)
            # notes are the agent's scratchpad: their edits are kept out of the human's activity feed
            visible = [k for k in changes if k != 'notes']
            if visible:
                data: dict[str, Any] = {'fields': visible}
                if 'assignee' in changes:
                    data['assignee'] = changes['assignee']
                if 'epic_id' in changes:
                    data['epic_id'] = changes['epic_id']
                if 'mr_url' in changes:
                    data['mr_url'] = changes['mr_url']
                if 'hidden' in changes:
                    data['hidden'] = changes['hidden']
                if 'component' in changes:
                    data['component'] = changes['component']
                if 'cli' in changes:
                    data['cli'] = changes['cli']
                if 'status' in changes:
                    data['status'] = {'from': task['status'], 'to': changes['status']}
                self._event(conn, task_id, 'edit', actor, author, data=data)
            else:
                conn.execute('UPDATE tasks SET updated_at = ? WHERE id = ?', (now(), task_id))
        return self.get_task(task_id)

    def move(
        self,
        task_id: int,
        status: str,
        actor: str,
        author: str,
        note: str = '',
        data: dict[str, Any] | None = None,
        check_verdict: bool = True,
    ) -> Task:
        """status='next' follows the column's `next` link. `data` is stored on the status event (e.g. a verdict).
        `check_verdict=False` is for the runner's own fallback move to `on_fail`, which is not an agent's choice.
        An agent never closes a task (moves it into a done column), not even with a verdict: the human accepts the result."""
        self._check_actor(actor)
        task = self.get_task(task_id)
        if status == 'next':
            status = self.column(task['status'], task['project']).get('next') or ''
            if not status:
                raise ValueError(tr('column {id} has no next column', id=task['status']))
        status = self.check_status(status, task['project'])
        if check_verdict and actor == 'agent':
            self._check_not_closing(status, task['project'], task['status'], task['project'])
            if not (data or {}).get('verdict'):
                self._check_verdict_skip(task, status)
        with self._tx() as conn:
            if task['status'] == status:
                if note.strip():
                    self._event(conn, task_id, 'comment', actor, author, body=note)
            else:
                conn.execute('UPDATE tasks SET status = ? WHERE id = ?', (status, task_id))
                conn.execute('UPDATE tasks SET rank = NULL WHERE id = ?', (task_id,))  # lands on top of new column
                self._event(
                    conn,
                    task_id,
                    'status',
                    actor,
                    author,
                    body=note,
                    data={'from': task['status'], 'to': status, **(data or {})},
                )
        return self.get_task(task_id)

    def _done_ids(self, project: str) -> set[str]:
        return {c['id'] for c in self.columns(project) if c['role'] == 'done'}

    def _check_not_closing(
        self, status: str, project: str, old_status: str | None = None, old_project: str = ''
    ) -> None:
        """Only the human closes a task: an agent may not put a task into the column `status` of `project` if it has
        the done role. `old_status`/`old_project` are where the task is now (None: a new task); a task that is already
        done may move between done columns. This guards against an agent's slip, not
        against someone who claims to be the human (`tandem --as human` outside a board session)."""
        if status not in self._done_ids(project):
            return
        if old_status is not None and old_status in self._done_ids(old_project):
            return
        raise ValueError(
            tr('only the human closes a task: {id} is a done column. Leave the task for the human to accept', id=status)
        )

    def _check_verdict_skip(self, task: Task, status: str) -> None:
        """An agent leaves a column that asks for a verdict (AI review, a custom step that can send work back) only
        with `tandem review`: a plain move would let a task with open findings slip past rework. Without a verdict an
        agent may only give up: move the task to the column's `on_fail` (what its prompt names) or a waiting column."""
        if not self.settings()['features']['agent_jobs']:
            return  # no AI reviewer runs: whoever moves the task is not skipping its verdict
        columns = self.columns(task['project'])
        column = next((c for c in columns if c['id'] == task['status']), None)
        if column is None or not column['on_changes'] or column['job'] not in ('review', 'custom'):
            return
        allowed = {task['status'], column['on_fail']} | {c['id'] for c in columns if c['role'] == 'waiting'}
        if status not in allowed:
            raise ValueError(
                tr(
                    'column {id} needs a verdict: use `tandem review {task} approve|changes -m "..."`',
                    id=column['id'],
                    task=task['id'],
                )
            )

    def comment(self, task_id: int, body: str, actor: str, author: str) -> None:
        self._check_actor(actor)
        if not body.strip():
            raise ValueError(tr('empty comment'))
        self.get_task(task_id)
        with self._tx() as conn:
            self._event(conn, task_id, 'comment', actor, author, body=body)

    def _insert_artifact(self, conn: sqlite3.Connection, task_id: int, **cols: Any) -> int:
        cols['task_id'] = task_id
        cols['created_at'] = now()
        names = ', '.join(cols)
        marks = ', '.join('?' for _ in cols)
        cur = conn.execute(f'INSERT INTO artifacts ({names}) VALUES ({marks})', tuple(cols.values()))
        art_id = int(cur.lastrowid or 0)
        self._event(
            conn,
            task_id,
            'artifact',
            cols['actor'],
            cols['author'],
            data={'artifact_id': art_id, 'kind': cols['kind'], 'name': cols['name']},
        )
        return art_id

    def add_file(
        self, task_id: int, content: bytes, name: str, actor: str, author: str, mime: str | None = None
    ) -> dict[str, Any]:
        self._check_actor(actor)
        self.get_task(task_id)
        mime = mime if mime and mime != 'application/octet-stream' else guess_mime(name)
        with self._tx() as conn:
            art_id = self._insert_artifact(
                conn, task_id, kind='file', name=name, mime=mime, size=len(content), actor=actor, author=author
            )
            rel = f'{task_id}/{art_id}_{safe_name(name)}'
            dest = self.files / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            conn.execute('UPDATE artifacts SET path = ? WHERE id = ?', (rel, art_id))
        return self.artifact(art_id)

    def add_link(self, task_id: int, url: str, actor: str, author: str, name: str = '') -> dict[str, Any]:
        self._check_actor(actor)
        self.get_task(task_id)
        if not re.match(r'^[a-z][a-z0-9+.\-]*://', url, re.IGNORECASE):
            raise ValueError(tr('a link must start with a scheme, e.g. https://'))
        with self._tx() as conn:
            art_id = self._insert_artifact(
                conn, task_id, kind='link', name=name or url, url=url, actor=actor, author=author
            )
        return self.artifact(art_id)

    def add_text(
        self, task_id: int, name: str, content: str, actor: str, author: str, mime: str = 'text/markdown'
    ) -> dict[str, Any]:
        self._check_actor(actor)
        self.get_task(task_id)
        with self._tx() as conn:
            art_id = self._insert_artifact(
                conn,
                task_id,
                kind='text',
                name=name,
                content=content,
                mime=mime,
                size=len(content.encode()),
                actor=actor,
                author=author,
            )
        return self.artifact(art_id)

    def delete_task(self, task_id: int) -> None:
        self.get_task(task_id)
        with self._tx() as conn:
            conn.execute('DELETE FROM tasks WHERE id = ?', (task_id,))
        shutil.rmtree(self.files / str(task_id), ignore_errors=True)

    # ---------- settings and workflow ----------

    def _setting(self, key: str) -> Any:
        with self._tx() as conn:
            row = conn.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _set_setting(self, key: str, value: Any, conn: sqlite3.Connection | None = None) -> None:
        sql = 'INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value'
        if conn is not None:
            conn.execute(sql, (key, json.dumps(value, ensure_ascii=False)))
            return
        with self._tx() as c:
            c.execute(sql, (key, json.dumps(value, ensure_ascii=False)))

    def settings(self) -> Settings:
        """Board settings; `columns` are the board's own, used by every project without columns of its own."""
        return cast(Settings, deep_merge(DEFAULT_SETTINGS, self._setting('board') or {}))

    def update_settings(
        self,
        patch: dict[str, Any],
        moves: dict[str, str] | None = None,
        project: str | None = None,
        all_projects: bool = False,
    ) -> Settings:
        """Changes board settings. Columns go to `project` if given, else to the board (projects without their own);
        `all_projects=True` gives every project the board's columns. Removing a column that still has tasks needs
        `moves` {old_column: new_column}."""
        current = self.settings()
        new: dict[str, Any] = deep_merge(
            current, {k: v for k, v in patch.items() if k in DEFAULT_SETTINGS and k != 'columns'}
        )
        new['agent'] = normalize_agent(new['agent'])
        new['features'] = {k: bool(new['features'].get(k)) for k in DEFAULT_SETTINGS['features']}
        new['onboarded'] = bool(new['onboarded'])
        columns = normalize_columns(patch['columns']) if 'columns' in patch else None
        project = (project or '').strip() or None
        if project is not None and all_projects:
            raise ValueError(tr('choose either a project or all projects'))
        if project is None and columns is not None:
            new['columns'] = columns
        own = [] if all_projects else list(self.project_columns())
        with self._tx() as conn:
            if project is None:  # board columns: tasks of every project that keeps no columns of its own
                self._fit_tasks(conn, new['columns'], moves or {}, exclude=own)
                if all_projects:
                    conn.execute("DELETE FROM settings WHERE key LIKE 'columns:%'")
            elif columns is not None:
                self._fit_tasks(conn, columns, moves or {}, project=project)
                self._set_setting(f'columns:{project}', columns, conn)
            self._set_setting('board', {k: v for k, v in new.items() if k in DEFAULT_SETTINGS}, conn)
        return self.settings()

    @staticmethod
    def _fit_tasks(
        conn: sqlite3.Connection,
        columns: list[Column],
        moves: dict[str, str],
        project: str | None = None,
        exclude: list[str] | None = None,
    ) -> None:
        """Moves tasks of removed columns as `moves` says: of one project, or of all projects except `exclude`."""
        ids = {c['id'] for c in columns}
        if project is not None:
            where, params = 'project = ?', [project]
        else:
            exclude = exclude or []
            where, params = f'project NOT IN ({", ".join("?" * len(exclude))})', list(exclude)
        for status, n in conn.execute(f'SELECT status, COUNT(*) FROM tasks WHERE {where} GROUP BY status', params):
            if status in ids:
                continue
            target = moves.get(status)
            if target not in ids:
                raise ValueError(tr('column {id} still has {n} task(s): choose where to move them', id=status, n=n))
            conn.execute(
                f'UPDATE tasks SET status = ?, rank = NULL WHERE status = ? AND {where}', (target, status, *params)
            )

    def setup(
        self,
        mode: str,
        prioritize: bool = True,
        review: bool = False,
        rework: bool = False,
        work: bool = False,
        model: str | None = None,
        sessions: str | None = None,
        terminal: str | None = None,
        project: str | None = None,
        all_projects: bool = False,
    ) -> Settings:
        """The onboarding in one call: columns from the answers, agent switches, tasks of removed columns moved.
        The columns go to `project` if given, else to the board (and to every project with `all_projects`)."""
        columns = normalize_columns(preset(mode, review=review, rework=rework, work=work))
        fallback = self._default_status(columns)
        patch: dict[str, Any] = {
            'columns': columns,
            'features': {'prioritize': prioritize, 'agent_jobs': review or rework or work},
            'onboarded': True,
        }
        agent = {k: v for k, v in (('model', model), ('sessions', sessions), ('terminal', terminal)) if v is not None}
        if agent:
            patch['agent'] = agent
        if project:
            moves = auto_moves(self.columns(project), columns, fallback)
        else:
            olds = [self.columns()] + (list(self.project_columns().values()) if all_projects else [])
            moves = {k: v for old in olds for k, v in auto_moves(old, columns, fallback).items()}
        return self.update_settings(patch, moves=moves, project=project, all_projects=all_projects)

    def project_columns(self) -> dict[str, list[Column]]:
        """Projects that have columns of their own (their own flow) and these columns."""
        with self._tx() as conn:
            rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE 'columns:%' ORDER BY key").fetchall()
        return {r['key'].removeprefix('columns:'): json.loads(r['value']) for r in rows}

    def columns(self, project: str | None = None) -> list[Column]:
        """Columns of a project: its own, or the board's. Without a project: the board's columns."""
        own: list[Column] | None = self._setting(f'columns:{project}') if project else None
        return own or self.settings()['columns']

    def reset_columns(self, project: str) -> None:
        """The project goes back to the board's columns; tasks in columns the board lacks go to a column like theirs."""
        if not self._setting(f'columns:{project}'):
            return
        board = self.settings()['columns']
        moves = auto_moves(self.columns(project), board, self._default_status(board))
        with self._tx() as conn:
            self._fit_tasks(conn, board, moves, project=project)
            conn.execute('DELETE FROM settings WHERE key = ?', (f'columns:{project}',))

    def statuses(self, project: str | None = None) -> list[str]:
        """Column ids of a project; without a project: the board's, then those only some projects have."""
        ids = [c['id'] for c in self.columns(project)]
        if project is None:
            for cols in self.project_columns().values():
                ids += [c['id'] for c in cols if c['id'] not in ids]
        return ids

    def done_statuses(self, project: str | None = None) -> set[str]:
        """Done columns of a project; without a project: of the board and of every project."""
        sets = [self.columns(project)] + (list(self.project_columns().values()) if project is None else [])
        return {c['id'] for cols in sets for c in cols if c['role'] == 'done'}

    def column(self, status: str, project: str | None = None) -> Column:
        columns = self.columns(project)
        found = next((c for c in columns if c['id'] == status), None)
        if found is None:
            raise ValueError(
                tr(
                    'unknown status {status!r}; allowed: {allowed}',
                    status=status,
                    allowed=', '.join(c['id'] for c in columns),
                )
            )
        return found

    def check_status(self, status: str, project: str | None = None) -> str:
        return self.column(status, project)['id']

    @staticmethod
    def _default_status(columns: list[Column]) -> str:
        queues = [c['id'] for c in columns if c['role'] == 'queue']
        return 'todo' if 'todo' in queues else queues[-1]

    def first_queue(self, project: str | None = None) -> str:
        """The first queue column: the one prioritization orders unless told otherwise."""
        return next(c['id'] for c in self.columns(project or None) if c['role'] == 'queue')

    def default_status(self, project: str | None = None) -> str:
        """Where new tasks land: 'todo' if the columns have it, otherwise the last queue column before work starts."""
        return self._default_status(self.columns(project))

    def status_label(self, status: str, project: str | None = None) -> str:
        c = next((c for c in self.columns(project) if c['id'] == status), None)
        if c is None and project is None:
            c = next((c for cols in self.project_columns().values() for c in cols if c['id'] == status), None)
        if c and c['label']:
            return c['label']
        return tr(DEFAULT_LABELS.get(status, status))

    def fit_status(self, status: str, old_project: str, new_project: str) -> str:
        """Where a task in `status` lands when it moves to another project: the same column if the new project has
        it, else a column with the same role, else where new tasks land."""
        return self._fit_status(status, self.columns(old_project), self.columns(new_project))

    @classmethod
    def _fit_status(cls, status: str, old: list[Column], new: list[Column]) -> str:
        if any(c['id'] == status for c in new):
            return status
        role = next((c['role'] for c in old if c['id'] == status), '')
        return next((c['id'] for c in new if c['role'] == role), cls._default_status(new))

    def project_settings(self, name: str) -> ProjectSettings:
        """Per-project agent settings: rules for each job (a skill like /review-mr, a file path or inline text)."""
        base = {
            'key': '',  # '' = made from the name (default_key): tandemboard -> TAN, my-app -> MA
            'cli': '',  # '' = the board's agent CLI
            'sessions': '',  # '' = the board's choice: background | terminal
            'model': '',
            'allowed_tools': [],
            'rules': {'work': '', 'review': '', 'rework': '', 'prioritize': ''},
        }
        return cast(ProjectSettings, deep_merge(base, self._setting(f'project:{name}') or {}))

    def update_project_settings(self, name: str, patch: dict[str, Any]) -> ProjectSettings:
        new = deep_merge(self.project_settings(name), patch)
        new['key'] = str(new['key'] or '').strip().upper()
        if not new['key'] and name:  # cleared: back to the automatic key, without clashing with other projects
            new['key'] = self._free_key(name)
        elif new['key']:
            if not re.fullmatch(r'[^\W\d_][^\W_]{0,9}', new['key']):
                raise ValueError(tr('a project key is 1-10 letters and digits and starts with a letter'))
            taken = [p for p, k in self.project_keys().items() if p != name and k == new['key']]
            if taken:
                raise ValueError(tr('key {key} is used by project {name}', key=new['key'], name=taken[0]))
        new['model'] = str(new['model'] or '').strip()
        new['cli'] = str(new['cli'] or '').strip()
        if new['cli'] not in ('', *CLIS):
            raise ValueError(tr('cli must be one of {values}', values=', '.join(CLIS)))
        new['sessions'] = str(new['sessions'] or '').strip()
        if new['sessions'] not in ('', *SESSIONS):
            raise ValueError(tr('sessions must be one of {values}', values=', '.join(SESSIONS)))
        new['allowed_tools'] = [str(t).strip() for t in new['allowed_tools'] if str(t).strip()]
        new['rules'] = {k: str(new['rules'].get(k) or '') for k in ('work', 'review', 'rework', 'prioritize')}
        self._set_setting(f'project:{name}', new)
        return cast(ProjectSettings, new)

    # ---------- order inside columns ----------

    def reorder(self, ids: list[int]) -> None:
        """Puts the tasks on top of their columns in the given order; the rest keep their order below."""
        tasks = [self.get_task(i) for i in dict.fromkeys(ids)]
        with self._tx() as conn:
            for status in dict.fromkeys(t['status'] for t in tasks):
                first = [t['id'] for t in tasks if t['status'] == status]
                rest = [
                    r[0]
                    for r in conn.execute(
                        'SELECT id FROM tasks WHERE status = ? ORDER BY rank IS NULL, rank, updated_at DESC, id DESC',
                        (status,),
                    )
                    if r[0] not in first
                ]
                for pos, tid in enumerate(first + rest, start=1):
                    conn.execute('UPDATE tasks SET rank = ? WHERE id = ?', (pos, tid))

    def set_rank_note(self, task_id: int, note: str) -> None:
        self.get_task(task_id)
        with self._tx() as conn:
            conn.execute('UPDATE tasks SET rank_note = ? WHERE id = ?', (note.strip(), task_id))

    # ---------- agent runs ----------

    def create_run(self, kind: str, **cols: Any) -> Run:
        if kind not in RUN_KINDS:
            raise ValueError(tr('unknown run kind {kind!r}', kind=kind))
        cols = {k: v for k, v in cols.items() if v is not None}
        cols.update(kind=kind, status='queued', created_at=now())
        names = ', '.join(cols)
        with self._tx() as conn:
            cur = conn.execute(
                f'INSERT INTO runs ({names}) VALUES ({", ".join("?" for _ in cols)})', tuple(cols.values())
            )
            run_id = int(cur.lastrowid or 0)
        return self.get_run(run_id)

    def update_run(self, run_id: int, **cols: Any) -> Run:
        if cols:
            sets = ', '.join(f'{k} = ?' for k in cols)
            with self._tx() as conn:
                conn.execute(f'UPDATE runs SET {sets} WHERE id = ?', (*cols.values(), run_id))
        return self.get_run(run_id)

    def update_run_if(self, run_id: int, statuses: tuple[str, ...], **cols: Any) -> Run | None:
        """Update a run only while its status is one of `statuses`, in one statement, so two processes (the
        runner, a hook, `tandem run --cancel`) cannot both finish it. None if the run was in another status."""
        sets = ', '.join(f'{k} = ?' for k in cols)
        marks = ', '.join('?' for _ in statuses)
        with self._tx() as conn:
            cur = conn.execute(
                f'UPDATE runs SET {sets} WHERE id = ? AND status IN ({marks})', (*cols.values(), run_id, *statuses)
            )
            changed = cur.rowcount > 0
        return self.get_run(run_id) if changed else None

    def get_run(self, run_id: int) -> Run:
        with self._tx() as conn:
            row = conn.execute('SELECT * FROM runs WHERE id = ?', (run_id,)).fetchone()
        if row is None:
            raise NotFoundError(tr('run {id} not found', id=run_id))
        return cast(Run, dict(row))

    def list_runs(
        self,
        task_id: int | None = None,
        status: str | None = None,
        limit: int = 50,
        tray: bool = False,
        project: str | None = None,
    ) -> list[Run]:
        where: list[str] = []
        params: list[Any] = []
        if task_id is not None:
            where.append('task_id = ?')
            params.append(task_id)
        if status is not None:
            where.append('status = ?')
            params.append(status)
        if tray:  # the Agents page hides sessions the human cleared; the task keeps them
            where.append('dismissed = 0')
        if project is not None:  # '' is "no project"
            where.append('project = ?')
            params.append(project)
        scope = ' WHERE ' + ' AND '.join(where) if where else ''
        if tray:
            # Limit only history. A busy project must never push a live session out of the counter or controls.
            sql = f"""
                WITH scoped AS (SELECT id, status FROM runs{scope}),
                history AS (SELECT id FROM scoped WHERE status NOT IN ('queued', 'running') ORDER BY id DESC LIMIT ?)
                SELECT * FROM runs WHERE id IN (
                    SELECT id FROM scoped WHERE status IN ('queued', 'running') UNION ALL SELECT id FROM history
                ) ORDER BY id DESC
            """
        else:
            sql = 'SELECT * FROM runs' + scope + ' ORDER BY id DESC LIMIT ?'
        with self._tx() as conn:
            return [cast(Run, dict(r)) for r in conn.execute(sql, (*params, limit))]

    def dismiss_runs(self, project: str | None = None) -> int:
        """Clear finished sessions from the tray (of one project, or all). They stay on their tasks, with logs."""
        sql = "UPDATE runs SET dismissed = 1 WHERE dismissed = 0 AND status NOT IN ('queued', 'running')"
        params: tuple[str, ...] = ()
        if project is not None:
            sql += ' AND project = ?'
            params = (project,)
        with self._tx() as conn:
            return conn.execute(sql, params).rowcount

    def events_after(self, event_id: int, *kinds: str) -> list[dict[str, Any]]:
        kinds = kinds or ('status',)
        marks = ', '.join('?' * len(kinds))
        with self._tx() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f'SELECT * FROM events WHERE id > ? AND kind IN ({marks}) ORDER BY id', (event_id, *kinds)
                )
            ]
        for r in rows:
            r['data'] = json.loads(r['data'] or '{}')
        return rows

    def last_event_id(self) -> int:
        with self._tx() as conn:
            return int(conn.execute('SELECT COALESCE(MAX(id), 0) FROM events').fetchone()[0])

    # ---------- pausing the queue (Stop all) ----------

    def _pause(self, conn: sqlite3.Connection | None = None) -> PauseState:
        if conn is None:
            raw = self._setting(PAUSE_KEY)
        else:
            row = conn.execute('SELECT value FROM settings WHERE key = ?', (PAUSE_KEY,)).fetchone()
            raw = json.loads(row[0]) if row else None
        raw = raw if isinstance(raw, dict) else {}
        return {
            'board': bool(raw.get('board')),
            'projects': sorted({str(p) for p in raw.get('projects') or []}),
            'at': str(raw.get('at') or ''),
        }

    def pause_state(self) -> PauseState:
        """Whose queue is paused: {'board': bool, 'projects': [names], 'at': when}. Queued runs wait while paused."""
        return self._pause()

    def set_paused(self, paused: bool, project: str | None = None) -> PauseState:
        """Pause or resume the queue of one project, or of the whole board (`project` None). Resuming the board resumes
        every project too."""
        with self._tx(immediate=True) as conn:
            state = self._pause(conn)
            if project is None:
                state['board'] = paused
                if not paused:
                    state['projects'] = []
            elif paused:
                state['projects'] = sorted({*state['projects'], project})
            else:
                state['projects'] = [p for p in state['projects'] if p != project]
            if paused:
                state['at'] = now()
            elif not state['board'] and not state['projects']:
                state['at'] = ''
            self._set_setting(PAUSE_KEY, state, conn)
        return state

    def queue_paused(self, project: str) -> bool:
        """Whether queued runs of this project must wait (a run without a project waits only for a board pause)."""
        state = self._pause()
        return state['board'] or project in state['projects']

    def runner_cursor(self) -> int | None:
        cursor = self._setting('runner_cursor')
        return None if cursor is None else int(cursor)

    def set_runner_cursor(self, event_id: int) -> None:
        self._set_setting('runner_cursor', event_id)

    # ---------- epics ----------

    def list_epics(self, include_closed: bool = True, project: str | None = None) -> list[dict[str, Any]]:
        where = [] if include_closed else ["status = 'open'"]
        params: list[Any] = []
        if project is not None:
            where.append('project = ?')
            params.append(project)
        sql = 'SELECT * FROM epics' + (' WHERE ' + ' AND '.join(where) if where else '') + ' ORDER BY id DESC'
        with self._tx() as conn:
            epics = [dict(r) for r in conn.execute(sql, params)]
            counts: dict[int, dict[str, int]] = {}
            for r in conn.execute(
                'SELECT epic_id, status, COUNT(*) AS n, MAX(updated_at) AS ts FROM tasks '
                'WHERE epic_id IS NOT NULL GROUP BY epic_id, status'
            ):
                counts.setdefault(r['epic_id'], {})[r['status']] = r['n']
                for e in epics:
                    if e['id'] == r['epic_id'] and r['ts'] > e['updated_at']:
                        e['updated_at'] = r['ts']  # activity on the epic's tasks
            tags = self._tags_by(conn, 'epic_tags', 'epic_id')
        self._with_ref(epics, epics=True)
        own = self.project_columns()
        board = self.columns()
        for e in epics:
            cols = own.get(e['project']) or board
            done = {c['id'] for c in cols if c['role'] == 'done'}
            order = [c['id'] for c in cols]
            e['tags'] = tags.get(e['id'], [])
            c = counts.get(e['id'], {})
            e['counts'] = {s: c.get(s, 0) for s in [*order, *(k for k in c if k not in order)]}
            e['total'] = sum(c.values())
            e['done'] = sum(n for s, n in c.items() if s in done)
        return epics

    def get_epic(self, epic_id: int) -> dict[str, Any]:
        with self._tx() as conn:
            row = conn.execute('SELECT * FROM epics WHERE id = ?', (epic_id,)).fetchone()
            tags = self._tags_by(conn, 'epic_tags', 'epic_id').get(epic_id, [])
        if row is None:
            raise NotFoundError(tr('epic E-{id} not found', id=epic_id))
        epic = dict(row, tags=tags)
        self._with_ref([epic], epics=True, keys={})
        return epic

    def epic_detail(self, epic_id: int) -> dict[str, Any]:
        epic = next((e for e in self.list_epics() if e['id'] == epic_id), None)
        if epic is None:
            raise NotFoundError(tr('epic E-{id} not found', id=epic_id))
        return {'epic': epic, 'tasks': self.list_tasks(epic_id=epic_id)}

    def create_epic(
        self,
        title: str,
        description: str = '',
        project: str = '',
        notes: str = '',
        tags: list[str] | None = None,
        tasks_hidden: bool = False,
    ) -> dict[str, Any]:
        if not title.strip():
            raise ValueError(tr('empty title'))
        self.ensure_key(project.strip())
        ts = now()
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                'INSERT INTO epics (title, description, notes, project, tasks_hidden, num, created_at, updated_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    title.strip(),
                    description,
                    notes,
                    project.strip(),
                    int(tasks_hidden),
                    self._next_num(conn, 'epics', project.strip()),
                    ts,
                    ts,
                ),
            )
            epic_id = int(cur.lastrowid or 0)
            clean = self._canon_tags(conn, tags or [])
            conn.executemany('INSERT INTO epic_tags (epic_id, tag) VALUES (?, ?)', [(epic_id, t) for t in clean])
        return self.get_epic(epic_id)

    def set_epic_tags(
        self, epic_id: int, add: list[str] | None = None, remove: list[str] | None = None
    ) -> dict[str, Any]:
        epic = self.get_epic(epic_id)
        have = {t.lower(): t for t in epic['tags']}
        with self._tx() as conn:
            added = [t for t in self._canon_tags(conn, add or []) if t.lower() not in have]
            removed = [have[t.lower()] for t in self._canon_tags(conn, remove or []) if t.lower() in have]
            if not added and not removed:
                return epic
            conn.executemany(
                'INSERT OR IGNORE INTO epic_tags (epic_id, tag) VALUES (?, ?)', [(epic_id, t) for t in added]
            )
            conn.executemany('DELETE FROM epic_tags WHERE epic_id = ? AND tag = ?', [(epic_id, t) for t in removed])
            conn.execute('UPDATE epics SET updated_at = ? WHERE id = ?', (now(), epic_id))
        return self.get_epic(epic_id)

    def set_epic_board(self, epic_id: int, show: bool, actor: str, author: str) -> dict[str, Any]:
        """Show all tasks of the epic on the board (and create new ones visible), or hide them again."""
        self._check_actor(actor)
        self.get_epic(epic_id)
        with self._tx() as conn:
            conn.execute(
                'UPDATE epics SET tasks_hidden = ?, updated_at = ? WHERE id = ?', (int(not show), now(), epic_id)
            )
            ids = [
                r[0]
                for r in conn.execute('SELECT id FROM tasks WHERE epic_id = ? AND hidden = ?', (epic_id, int(show)))
            ]
            for tid in ids:
                conn.execute('UPDATE tasks SET hidden = ? WHERE id = ?', (int(not show), tid))
                self._event(conn, tid, 'edit', actor, author, data={'fields': ['hidden'], 'hidden': int(not show)})
        return self.get_epic(epic_id)

    def update_epic(self, epic_id: int, actor: str = 'human', author: str = '', **fields: Any) -> dict[str, Any]:
        """A new project takes the epic's tasks along: an epic and its tasks are always in one project.

        The tasks keep their component, as a single task moved with `update_task` does.
        """
        epic = self.get_epic(epic_id)
        changes = {k: v for k, v in fields.items() if k in EPIC_EDITABLE and v is not None and v != epic[k]}
        if 'title' in changes and not str(changes['title']).strip():
            raise ValueError(tr('empty title'))
        if 'status' in changes and changes['status'] not in EPIC_STATUSES:
            raise ValueError(tr('epic status must be one of {values}', values=EPIC_STATUSES))
        if 'project' in changes:
            changes['project'] = str(changes['project']).strip()
            self.ensure_key(changes['project'])
        if changes:
            ts = now()
            with self._tx(immediate='project' in changes) as conn:
                if 'project' in changes:  # the epic gets the next number of its new project
                    changes['num'] = self._next_num(conn, 'epics', changes['project'])
                sets = ', '.join(f'{k} = ?' for k in changes)
                conn.execute(f'UPDATE epics SET {sets}, updated_at = ? WHERE id = ?', (*changes.values(), ts, epic_id))
                if 'project' in changes:  # its tasks move with it, each gets the next number of the new project
                    rows = conn.execute(
                        'SELECT id, project, status FROM tasks WHERE epic_id = ? AND project != ? ORDER BY id',
                        (epic_id, changes['project']),
                    ).fetchall()
                    new_cols = self.columns(changes['project'])
                    fits = []  # (task, old status, column in the new project's flow)
                    for tid, project, status in rows:
                        fitted = self._fit_status(status, self.columns(project), new_cols)
                        if actor == 'agent':  # as for a single task; raising rolls back the whole edit
                            self._check_not_closing(fitted, changes['project'], status, project)
                        fits.append((tid, status, fitted))
                    for tid, status, fitted in fits:
                        num = self._next_num(conn, 'tasks', changes['project'])
                        conn.execute(
                            'UPDATE tasks SET project = ?, num = ?, updated_at = ? WHERE id = ?',
                            (changes['project'], num, ts, tid),
                        )
                        data: dict[str, Any] = {'fields': ['project']}
                        # and a column of the new project's flow, as `update_task` does for a single task
                        if fitted != status:
                            conn.execute('UPDATE tasks SET status = ?, rank = NULL WHERE id = ?', (fitted, tid))
                            data = {'fields': ['project', 'status'], 'status': {'from': status, 'to': fitted}}
                        self._event(conn, tid, 'edit', actor, author, data=data)
        return self.get_epic(epic_id)

    def delete_epic(self, epic_id: int) -> None:
        """The epic's tasks stay, they just lose the link."""
        self.get_epic(epic_id)
        with self._tx() as conn:
            # hidden tasks without an epic would be lost, so they go back to the board
            conn.execute('UPDATE tasks SET epic_id = NULL, hidden = 0 WHERE epic_id = ?', (epic_id,))
            conn.execute('DELETE FROM epics WHERE id = ?', (epic_id,))
