import json
import sqlite3
from pathlib import Path

import pytest

from tandemboard import db
from tandemboard.db import SCHEMA_VERSION, Board, NotFoundError, SchemaTooNewError, default_key, migrate

FIXTURES = Path(__file__).parent / 'fixtures'


def test_create_task_records_event_and_tags(board: Board) -> None:
    t = board.create_task('Search should work', 'agent', 'claude', tags=['api', 'API', ' urgent '])
    assert t['id'] == 1
    assert t['status'] == 'todo'
    assert t['tags'] == ['api', 'urgent']
    events = board.detail(1)['events']
    assert [e['kind'] for e in events] == ['created']


def test_tags_reuse_existing_spelling(board: Board) -> None:
    board.create_task('a', 'human', 'me', tags=['API'])
    t = board.create_task('b', 'human', 'me', tags=['api'])
    assert t['tags'] == ['API']
    assert board.tags() == [{'name': 'API', 'count': 2, 'epics': 0}]


def test_move_changes_status_and_same_status_note_becomes_comment(board: Board) -> None:
    board.create_task('a', 'agent', 'claude')
    board.move(1, 'in_progress', 'agent', 'claude', note='plan')
    board.move(1, 'in_progress', 'agent', 'claude', note='still on it')
    kinds = [(e['kind'], e['body']) for e in board.detail(1)['events']]
    assert kinds[1:] == [('status', 'plan'), ('comment', 'still on it')]
    assert board.get_task(1)['status'] == 'in_progress'


def test_move_rejects_unknown_status(board: Board) -> None:
    board.create_task('a', 'agent', 'claude')
    with pytest.raises(ValueError, match='unknown status'):
        board.move(1, 'nope', 'agent', 'claude')


def test_update_none_keeps_fields_and_epic_zero_removes_epic(board: Board) -> None:
    e = board.create_epic('Goal')
    board.create_task('a', 'agent', 'claude', epic_id=e['id'])
    t = board.update_task(1, 'agent', 'claude', title=None, epic_id=None)
    assert t['epic_id'] == e['id']
    t = board.update_task(1, 'agent', 'claude', epic_id=0)
    assert t['epic_id'] is None


def test_notes_only_edit_creates_no_event(board: Board) -> None:
    board.create_task('a', 'agent', 'claude')
    board.update_task(1, 'agent', 'claude', notes='scratch')
    assert board.get_task(1)['notes'] == 'scratch'
    assert len(board.detail(1)['events']) == 1


def test_mr_url_must_be_http(board: Board) -> None:
    board.create_task('a', 'agent', 'claude')
    with pytest.raises(ValueError):
        board.update_task(1, 'agent', 'claude', mr_url='javascript:alert(1)')
    t = board.update_task(1, 'agent', 'claude', mr_url=' https://example.com/pull/3 ')
    assert t['mr_url'] == 'https://example.com/pull/3'


def test_hidden_epic_hides_new_tasks_until_published(board: Board) -> None:
    e = board.create_epic('Later', tasks_hidden=True)
    t1 = board.create_task('a', 'agent', 'claude', epic_id=e['id'])
    t2 = board.create_task('b', 'agent', 'claude', epic_id=e['id'], hidden=False)
    assert t1['hidden'] == 1 and t2['hidden'] == 0
    board.set_epic_board(e['id'], True, 'human', 'me')
    assert board.get_task(t1['id'])['hidden'] == 0
    assert board.create_task('c', 'agent', 'claude', epic_id=e['id'])['hidden'] == 0


def test_delete_epic_returns_hidden_tasks_to_board(board: Board) -> None:
    e = board.create_epic('Later', tasks_hidden=True)
    board.create_task('a', 'agent', 'claude', epic_id=e['id'])
    board.delete_epic(e['id'])
    t = board.get_task(1)
    assert t['epic_id'] is None and t['hidden'] == 0


def test_epic_progress_counts(board: Board) -> None:
    e = board.create_epic('Goal', tags=['q1'])
    board.create_task('a', 'agent', 'claude', epic_id=e['id'])
    board.create_task('b', 'human', 'me', epic_id=e['id'], status='done')
    d = board.epic_detail(e['id'])
    assert (d['epic']['done'], d['epic']['total'], d['epic']['tags']) == (1, 2, ['q1'])


def test_artifacts_file_link_text_and_delete(board: Board) -> None:
    board.create_task('a', 'agent', 'claude')
    f = board.add_file(1, b'hello', '../../evil name.md', 'agent', 'claude')
    assert f['mime'] == 'text/markdown' and '/' not in f['path'].split('/', 1)[1]
    assert board.artifact_path(f).read_bytes() == b'hello'
    with pytest.raises(ValueError):
        board.add_link(1, 'not a url', 'agent', 'claude')
    board.add_link(1, 'https://example.com', 'agent', 'claude')
    board.add_text(1, 'report', '# hi', 'agent', 'claude')
    assert len(board.detail(1)['artifacts']) == 3
    board.delete_task(1)
    assert not (board.files / '1').exists()
    with pytest.raises(NotFoundError):
        board.get_task(1)


def test_migrates_old_database(isolated_env: Path) -> None:
    isolated_env.mkdir(parents=True)
    conn = sqlite3.connect(isolated_env / 'board.db')
    conn.executescript(
        'CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT NOT NULL '
        "DEFAULT '', status TEXT NOT NULL DEFAULT 'todo', project TEXT NOT NULL DEFAULT '', assignee TEXT NOT NULL "
        "DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
        "INSERT INTO tasks (title, created_at, updated_at) VALUES ('old', 'x', 'x');"
    )
    conn.commit()
    conn.close()
    t = Board().get_task(1)
    assert t['title'] == 'old' and t['hidden'] == 0 and t['notes'] == '' and t['mr_url'] == ''


def test_project_keys_and_numbers(board: Board) -> None:
    assert [default_key(n) for n in ('tandemboard', 'my-cool-app', 'BackendApi', 'x')] == ['TAN', 'MCA', 'BA', 'X']
    a = board.create_task('a', 'human', 'me', project='tandem')
    b = board.create_task('b', 'human', 'me', project='tandemboard')  # same default key: gets TAN2
    assert (a['ref'], b['ref']) == ('TAN-1', 'TAN2-1')
    assert board.create_task('c', 'human', 'me')['ref'] == '#3'
    moved = board.update_task(b['id'], 'human', 'me', project='tandem')
    assert moved['ref'] == 'TAN-2' and board.resolve('tan-2') == b['id']
    board.update_project_settings('tandem', {'key': 'td'})
    assert board.get_task(a['id'])['ref'] == 'TD-1'
    with pytest.raises(ValueError):
        board.update_project_settings('tandemboard', {'key': 'TD'})
    with pytest.raises(ValueError):
        board.update_project_settings('tandemboard', {'key': '1x'})
    e = board.create_epic('E', project='other')
    assert e['ref'] == 'OTH-E1' and board.resolve('OTH-E1', epic=True) == e['id']
    board.create_task('d', 'human', 'me', project='other')
    assert board.rename_project('other', 'tandem') == 1
    assert sorted(t['ref'] for t in board.list_tasks(project='tandem')) == ['TD-1', 'TD-2', 'TD-3']
    assert board.get_epic(e['id'])['ref'] == 'TD-E1'


def test_old_boards_get_numbers(tmp_path: Path) -> None:
    first = Board(tmp_path)
    for p in ('x', 'y', 'x'):
        first.create_task('t', 'human', 'me', project=p)
    with sqlite3.connect(tmp_path / 'board.db') as conn:
        conn.execute('UPDATE tasks SET num = NULL')
        conn.execute('DROP TABLE counters')
        conn.execute("DELETE FROM settings WHERE key LIKE 'project:%'")
        conn.execute('PRAGMA user_version = 0')  # a board from before schema versions
    again = Board(tmp_path)
    assert [t['ref'] for t in sorted(again.list_tasks(), key=lambda t: t['id'])] == ['X-1', 'Y-1', 'X-2']
    assert again.project_settings('x')['key'] == 'X'


def test_keys_of_names_starting_with_a_digit(board: Board) -> None:
    assert [default_key(n) for n in ('2fa-service', '3d-viewer', '3d', '42')] == ['SER', 'VIE', 'P', 'P']
    t = board.create_task('a', 'human', 'me', project='2fa-service')
    assert t['ref'] == 'SER-1'
    assert board.update_project_settings('2fa-service', {'model': 'opus'})['key'] == 'SER'


def test_numbers_stay_unique_under_parallel_writes(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    Board(tmp_path).create_task('first', 'human', 'me', project='tandem')

    def add(i: int) -> str:
        return Board(tmp_path).create_task(f't{i}', 'agent', 'a', project='tandem')['ref']

    with ThreadPoolExecutor(8) as pool:
        refs = list(pool.map(add, range(24)))
    assert sorted(refs, key=lambda r: int(r.split('-')[1])) == [f'TAN-{i}' for i in range(2, 26)]
    with sqlite3.connect(tmp_path / 'board.db') as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tasks SET num = 1 WHERE num = 2 AND project = 'tandem'")


def test_old_boards_with_duplicate_numbers_are_renumbered(tmp_path: Path) -> None:
    first = Board(tmp_path)
    for _ in range(3):
        first.create_task('t', 'human', 'me', project='x')
    with sqlite3.connect(tmp_path / 'board.db') as conn:
        conn.execute('DROP INDEX tasks_num')
        conn.execute('UPDATE tasks SET num = 1 WHERE id = 2')
        conn.execute('PRAGMA user_version = 0')  # a board from before schema versions
    again = Board(tmp_path)
    assert [t['ref'] for t in sorted(again.list_tasks(), key=lambda t: t['id'])] == ['X-1', 'X-4', 'X-3']


def test_rename_takes_the_key_along_and_cleared_keys_do_not_clash(board: Board) -> None:
    board.create_task('a', 'human', 'me', project='old')
    board.rename_project('old', 'new')
    assert board.project_key('new') == 'OLD'
    assert board.create_task('b', 'human', 'me', project='old')['ref'] == 'OLD2-1'
    assert board.resolve('OLD-1') == 1
    board.create_task('c', 'human', 'me', project='tandem')
    board.create_task('d', 'human', 'me', project='tandemboard')  # TAN2
    assert board.update_project_settings('tandemboard', {'key': ''})['key'] == 'TAN2'


def test_numbers_are_never_reused(board: Board) -> None:
    board.create_task('a', 'human', 'me', project='x')
    last = board.create_task('b', 'human', 'me', project='x')
    board.delete_task(last['id'])
    assert board.create_task('c', 'human', 'me', project='x')['ref'] == 'X-3'
    board.update_task(3, 'human', 'me', project='y')  # moved away: X-3 stays taken
    assert board.create_task('d', 'human', 'me', project='x')['ref'] == 'X-4'
    e = board.create_epic('E', project='x')
    board.delete_epic(e['id'])
    assert board.create_epic('F', project='x')['ref'] == 'X-E2'
    board.create_task('e', 'human', 'me', project='z')
    gone = board.create_task('f', 'human', 'me', project='z')
    board.delete_task(gone['id'])
    board.rename_project('z', 'x')  # Z-1 → X-5; Z-2 was used, so the next one is X-7
    assert board.get_task(5)['ref'] == 'X-5'
    assert board.create_task('g', 'human', 'me', project='x')['ref'] == 'X-7'


def test_task_and_its_epic_are_in_one_project(board: Board) -> None:
    e = board.create_epic('Goal', project='alpha')
    t = board.create_task('a', 'agent', 'claude', epic_id=e['id'])  # no project: takes the epic's
    assert t['project'] == 'alpha' and t['epic_id'] == e['id']
    with pytest.raises(ValueError):
        board.create_task('b', 'agent', 'claude', project='beta', epic_id=e['id'])
    other = board.create_task('c', 'agent', 'claude', project='beta')
    with pytest.raises(ValueError):
        board.update_task(other['id'], 'agent', 'claude', epic_id=e['id'])
    with pytest.raises(ValueError):
        board.update_task(t['id'], 'agent', 'claude', project='beta')
    assert board.get_task(t['id'])['project'] == 'alpha'
    moved = board.update_task(other['id'], 'agent', 'claude', project='alpha', epic_id=e['id'])
    assert (moved['project'], moved['epic_id']) == ('alpha', e['id'])
    free = board.update_task(t['id'], 'agent', 'claude', project='beta', epic_id=0)
    assert (free['project'], free['epic_id']) == ('beta', None)


def test_epic_moving_to_another_project_takes_its_tasks(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    board.create_task('x', 'agent', 'claude', project='beta')
    e = board.create_epic('Goal', project='alpha')
    t = board.create_task('a', 'agent', 'claude', epic_id=e['id'], component='api')
    monkeypatch.setattr('tandemboard.db.now', lambda: '2099-01-01T00:00:00+00:00')
    board.update_epic(e['id'], 'human', 'me', project='beta')
    moved = board.get_task(t['id'])
    assert moved['project'] == 'beta' and moved['ref'] == 'BET-2'
    assert moved['updated_at'] == '2099-01-01T00:00:00+00:00'  # its ref changed, so it counts as updated
    assert moved['component'] == 'api'  # kept, as when a single task moves
    assert board.detail(t['id'])['events'][-1]['kind'] == 'edit'


def schema(path: Path) -> dict[str, list[str]]:
    """Columns of every table and the names of all indexes: what the code relies on, not the stored DDL text."""
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        shape = {t: sorted(r[1] for r in conn.execute(f'PRAGMA table_info({t})')) for t in tables}
        shape['indexes'] = sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'"))
    return shape


def old_board(root: Path) -> Path:
    """A board written by the first 0.1.0 build (before task numbers, project keys and terminal sessions)."""
    root.mkdir(parents=True)
    with sqlite3.connect(root / 'board.db') as conn:
        conn.executescript((FIXTURES / 'board-0.1.0.sql').read_text(encoding='utf-8'))
    return root / 'board.db'


def version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return conn.execute('PRAGMA user_version').fetchone()[0]


def test_fresh_board_gets_the_current_version(tmp_path: Path) -> None:
    Board(tmp_path)
    assert version(tmp_path / 'board.db') == SCHEMA_VERSION
    assert migrate(tmp_path / 'board.db') is False  # opening a current board changes nothing


def test_upgrade_from_a_0_1_0_board(tmp_path: Path) -> None:
    path = old_board(tmp_path / 'old')
    assert version(path) == 0
    board = Board(tmp_path / 'old')
    assert version(path) == SCHEMA_VERSION
    Board(tmp_path / 'fresh')
    assert schema(path) == schema(tmp_path / 'fresh' / 'board.db')
    # the data is kept, tasks and epics got numbers in their projects, projects got keys
    tasks = sorted(board.list_tasks(), key=lambda t: t['id'])
    assert [(t['title'], t['ref']) for t in tasks] == [
        ('Checkout page', 'SHO-1'),
        ('Fix login', 'SHO-2'),
        ('Inbox idea', '#3'),
    ]
    assert tasks[0]['status'] == 'in_progress' and tasks[0]['tags'] == ['p1', 'ui']
    assert board.get_task(tasks[1]['id'])['notes'] == 'see auth.py'
    assert board.get_epic(tasks[0]['epic_id'])['ref'] == 'SHO-E1'
    assert board.project_settings('shop')['model'] == 'opus'
    assert [d['project'] for d in board.project_dirs()] == ['shop']
    assert [e['kind'] for e in board.detail(tasks[1]['id'])['events']] == ['created', 'comment', 'artifact']
    run = board.list_runs()[0]
    assert (run['status'], run['cli'], run['mode']) == ('queued', 'claude', 'background')
    # and the board works as a new one
    assert board.create_task('next', 'human', 'me', project='shop')['ref'] == 'SHO-3'
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'


def test_the_update_saves_project_keys(tmp_path: Path) -> None:
    path = old_board(tmp_path / 'old')
    with sqlite3.connect(path) as conn:  # a second project whose default key clashes with shop's
        conn.execute(
            'INSERT INTO tasks (title, project, created_at, updated_at) '
            "SELECT 'other', 'shopping', created_at, updated_at FROM tasks LIMIT 1"
        )
    assert migrate(path) is True  # the keys are saved by the update itself, in its transaction
    with sqlite3.connect(path) as conn:
        saved = {
            k: json.loads(v) for k, v in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'project:%'")
        }
    assert saved['project:shop']['model'] == 'opus'  # other settings are kept
    assert {saved['project:shop']['key'], saved['project:shopping']['key']} == {'SHO', 'SHO2'}  # saved and distinct


def test_updates_run_in_order_and_only_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Board(tmp_path)
    applied: list[int] = []

    def v2(conn: sqlite3.Connection) -> None:
        applied.append(2)
        conn.execute("ALTER TABLE tasks ADD COLUMN estimate TEXT NOT NULL DEFAULT ''")

    def v3(conn: sqlite3.Connection) -> None:
        applied.append(3)
        conn.execute("UPDATE tasks SET estimate = 'S'")

    monkeypatch.setattr(db, 'MIGRATIONS', [*db.MIGRATIONS, v2, v3])
    monkeypatch.setattr(db, 'SCHEMA_VERSION', SCHEMA_VERSION + 2)
    Board(tmp_path).create_task('t', 'human', 'me')
    Board(tmp_path)
    assert applied == [2, 3]
    assert version(tmp_path / 'board.db') == SCHEMA_VERSION + 2


def test_a_failed_update_leaves_the_board_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Board(tmp_path).create_task('kept', 'human', 'me')

    def broken(conn: sqlite3.Connection) -> None:
        conn.execute('CREATE TABLE half_done (x INTEGER)')
        raise RuntimeError('boom')

    monkeypatch.setattr(db, 'MIGRATIONS', [*db.MIGRATIONS, broken])
    monkeypatch.setattr(db, 'SCHEMA_VERSION', SCHEMA_VERSION + 1)
    with pytest.raises(RuntimeError):
        Board(tmp_path)
    assert version(tmp_path / 'board.db') == SCHEMA_VERSION
    assert 'half_done' not in schema(tmp_path / 'board.db')
    monkeypatch.undo()
    assert [t['title'] for t in Board(tmp_path).list_tasks()] == ['kept']


def test_the_real_error_shows_when_sqlite_already_rolled_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Board(tmp_path)

    def disk_full(conn: sqlite3.Connection) -> None:
        conn.execute('ROLLBACK')  # what SQLite does by itself on SQLITE_FULL or an I/O error
        raise sqlite3.OperationalError('database or disk is full')

    monkeypatch.setattr(db, 'MIGRATIONS', [*db.MIGRATIONS, disk_full])
    monkeypatch.setattr(db, 'SCHEMA_VERSION', SCHEMA_VERSION + 1)
    with pytest.raises(sqlite3.OperationalError, match='disk is full'):
        Board(tmp_path)
    assert version(tmp_path / 'board.db') == SCHEMA_VERSION


def test_a_board_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    Board(tmp_path)
    with sqlite3.connect(tmp_path / 'board.db') as conn:
        conn.execute(f'PRAGMA user_version = {SCHEMA_VERSION + 1}')
    with pytest.raises(SchemaTooNewError, match='newer tandemboard'):
        Board(tmp_path)
    assert version(tmp_path / 'board.db') == SCHEMA_VERSION + 1


def test_task_agent_cli(board: Board) -> None:
    t = board.create_task('a', 'human', 'me', cli='codex')
    assert t['cli'] == 'codex' and board.list_tasks()[0]['cli'] == 'codex'
    t = board.update_task(t['id'], 'human', 'me', cli=' Claude ')
    assert t['cli'] == 'claude'
    assert board.detail(t['id'])['events'][-1]['data']['cli'] == 'claude'
    assert board.update_task(t['id'], 'human', 'me', cli='')['cli'] == ''  # back to the project's agent
    assert board.create_task('b', 'human', 'me')['cli'] == ''
    with pytest.raises(ValueError, match='agent must be one of'):
        board.update_task(t['id'], 'human', 'me', cli='gpt')
    with pytest.raises(ValueError, match='agent must be one of'):
        board.create_task('c', 'human', 'me', cli='gpt')
