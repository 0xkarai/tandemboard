import sqlite3
from pathlib import Path

import pytest

from tandemboard.db import Board, NotFoundError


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
    board.create_task('b', 'agent', 'claude', epic_id=e['id'], status='done')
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
