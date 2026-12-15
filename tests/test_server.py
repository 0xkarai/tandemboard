import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tandemboard.db import Board
from tandemboard.workflow import TEMPLATES


@pytest.fixture
def board() -> Board:
    from tandemboard import server

    server.board = Board()
    return server.board


@pytest.fixture
def client(board: Board) -> TestClient:
    from tandemboard import server

    return TestClient(server.app, headers={'X-Tandem': '1'})


@pytest.fixture
def bare() -> TestClient:
    """A client that behaves like another website: no X-Tandem header."""
    from tandemboard import server

    server.board = Board()
    return TestClient(server.app)


def new_task(client: TestClient, **fields: Any) -> dict[str, Any]:
    r = client.post('/api/tasks', json={'title': 'Task', **fields})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- protection against other websites ----------


@pytest.mark.parametrize(
    ('header', 'expected'),
    [
        ('localhost:7777', 'localhost'),
        ('127.0.0.1', '127.0.0.1'),
        ('[::1]:7777', '[::1]'),
        ('[::1]', '[::1]'),
        (' Evil.COM:80 ', 'evil.com'),
        ('', ''),
    ],
)
def test_host_name(header: str, expected: str) -> None:
    from tandemboard.server import host_name

    assert host_name(header) == expected


@pytest.mark.parametrize('host', ['localhost:7777', '127.0.0.1:7777', '[::1]:7777'])
def test_local_hosts_are_allowed(bare: TestClient, host: str) -> None:
    assert bare.get('/api/tasks', headers={'host': host}).status_code == 200


@pytest.mark.parametrize('host', ['evil.example', 'evil.example:7777', '127.0.0.1.nip.io', '[::2]:7777'])
def test_foreign_host_is_rejected(bare: TestClient, host: str) -> None:
    """DNS rebinding: a page on another name that resolves to 127.0.0.1 must not read the board."""
    for method, url in (('GET', '/api/tasks'), ('GET', '/'), ('POST', '/api/tasks')):
        r = bare.request(method, url, headers={'host': host, 'X-Tandem': '1'}, json={'title': 'x'})
        assert r.status_code == 403 and r.json()['detail'] == 'forbidden host'


@pytest.mark.parametrize(
    ('method', 'url', 'body'),
    [
        ('POST', '/api/tasks', {'title': 'x'}),
        ('PATCH', '/api/tasks/1', {'title': 'y'}),
        ('DELETE', '/api/tasks/1', None),
        ('POST', '/api/tasks/1/move', {'status': 'done'}),
        ('PATCH', '/api/settings', {'onboarded': True}),
        ('POST', '/api/setup', {'mode': 'simple'}),
        ('POST', '/api/prioritize', {}),
        ('POST', '/api/tasks/1/job', None),
        ('POST', '/api/runs/1/terminal', None),
    ],
)
def test_writes_need_the_tandem_header(bare: TestClient, method: str, url: str, body: Any) -> None:
    """A cross-site form or fetch cannot set a custom header without a CORS preflight."""
    from tandemboard import server

    server.board.create_task(title='Keep me', actor='human', author='h')
    r = bare.request(method, url, json=body)
    assert r.status_code == 403 and r.json()['detail'] == 'missing X-Tandem header'
    assert r.headers.get('access-control-allow-origin') is None
    assert server.board.get_task(1)['title'] == 'Keep me' and server.board.get_task(1)['status'] == 'todo'
    assert not server.board.settings()['onboarded']
    assert server.board.list_runs() == []


def test_header_must_be_exactly_one(bare: TestClient) -> None:
    for value in ('0', 'true', ''):
        assert bare.post('/api/tasks', json={'title': 'x'}, headers={'X-Tandem': value}).status_code == 403
    assert bare.post('/api/tasks', json={'title': 'x'}, headers={'X-Tandem': '1'}).status_code == 201


def test_reads_work_without_the_header(bare: TestClient) -> None:
    assert bare.get('/api/meta').status_code == 200
    assert bare.head('/').status_code in (200, 405)  # HEAD passes the middleware


def test_preflight_is_never_allowed(bare: TestClient) -> None:
    r = bare.options(
        '/api/tasks',
        headers={'Origin': 'https://evil.example', 'Access-Control-Request-Method': 'POST'},
    )
    assert r.headers.get('access-control-allow-origin') is None
    assert 'x-tandem' not in r.headers.get('access-control-allow-headers', '').lower()


# ---------- pages and meta ----------


def test_index_and_meta(client: TestClient) -> None:
    page = client.get('/')
    assert '<html' in page.text and page.headers['cache-control'] == 'no-store'
    meta = client.get('/api/meta').json()
    assert [s['id'] for s in meta['statuses']][:2] == ['backlog', 'todo']
    assert meta['lang'] == ''
    assert {'roles', 'templates', 'settings', 'assignees', 'epic_statuses', 'projects', 'tags', 'version'} <= set(meta)
    assert meta['statuses'][0]['custom_label'] == '' and meta['statuses'][0]['label']


def test_static_files(client: TestClient) -> None:
    from tandemboard import server

    some = next(p for p in server.STATIC.iterdir() if p.is_file())
    assert client.get(f'/static/{some.name}').status_code == 200


# ---------- tasks ----------


def test_task_lifecycle_as_human(client: TestClient) -> None:
    tid = new_task(client, title='From the browser', tags=['ui'])['id']
    assert client.post(f'/api/tasks/{tid}/move', json={'status': 'review'}).json()['status'] == 'review'
    assert client.patch(f'/api/tasks/{tid}', json={'mr_url': 'ftp://x'}).status_code == 400
    client.post(f'/api/tasks/{tid}/files', files={'file': ('a.txt', b'hi', 'text/plain')})
    d = client.get(f'/api/tasks/{tid}').json()
    assert d['events'][0]['actor'] == 'human'
    raw = client.get(f'/api/artifacts/{d["artifacts"][0]["id"]}/raw')
    assert raw.text == 'hi' and raw.headers['content-security-policy'] == 'sandbox'
    assert client.get('/api/tasks/999').status_code == 404


def test_the_human_accepts_what_the_agent_may_not_close(client: TestClient, board: Board) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review'], 'features': {'agent_jobs': True}})
    t = board.create_task('a', 'agent', 'claude', status='ai_review')
    board.move(t['id'], 'next', 'agent', 'claude', data={'verdict': 'approve'})
    with pytest.raises(ValueError, match='only the human closes'):
        board.move(t['id'], 'next', 'agent', 'claude')
    moved = client.post(f'/api/tasks/{t["id"]}/move', json={'status': 'done'}).json()
    assert moved['status'] == 'done'
    assert client.get(f'/api/tasks/{t["id"]}').json()['events'][-1]['actor'] == 'human'
    assert client.post('/api/tasks', json={'title': 'b', 'status': 'done'}).json()['status'] == 'done'


def test_list_and_filter_tasks(client: TestClient) -> None:
    epic = client.post('/api/epics', json={'title': 'E', 'project': 'shop'}).json()
    new_task(client, title='a', project='shop', tags=['api'], component='backend')
    new_task(client, title='b', project='shop', status='backlog', epic_id=epic['id'])
    new_task(client, title='c', project='blog')

    def titles(**params: Any) -> list[str]:
        return sorted(t['title'] for t in client.get('/api/tasks', params=params).json())

    assert titles() == ['a', 'b', 'c']
    assert titles(project='shop') == ['a', 'b']
    assert titles(status='backlog') == ['b']
    assert titles(epic=epic['id']) == ['b']
    assert titles(tag='api') == ['a']
    assert titles(component='backend') == ['a']


def test_create_task_validation(client: TestClient) -> None:
    assert client.post('/api/tasks', json={}).status_code == 422
    assert client.post('/api/tasks', json={'title': 'x', 'status': 'nope'}).status_code == 400
    assert client.post('/api/tasks', json={'title': 'x', 'assignee': 'robot'}).status_code == 400


def test_patch_task_and_unknown_status(client: TestClient) -> None:
    tid = new_task(client)['id']
    t = client.patch(f'/api/tasks/{tid}', json={'title': 'New', 'assignee': 'agent', 'notes': 'n'}).json()
    assert (t['title'], t['assignee'], t['notes']) == ('New', 'agent', 'n')
    assert client.patch(f'/api/tasks/{tid}', json={'mr_url': 'https://github.com/o/r/pull/1'}).json()['mr_url']
    assert client.patch(f'/api/tasks/{tid}', json={'mr_url': ''}).json()['mr_url'] == ''
    assert client.post(f'/api/tasks/{tid}/move', json={'status': 'nope'}).status_code == 400
    assert client.patch('/api/tasks/999', json={'title': 'x'}).status_code == 404


def test_tags_comments_links(client: TestClient) -> None:
    tid = new_task(client, tags=['a'])['id']
    assert client.post(f'/api/tasks/{tid}/tags', json={'add': ['b'], 'remove': ['a']}).json()['tags'] == ['b']
    assert client.post(f'/api/tasks/{tid}/comments', json={'body': 'hello'}).status_code == 201
    assert client.post(f'/api/tasks/{tid}/comments', json={'body': '  '}).status_code == 400
    link = client.post(f'/api/tasks/{tid}/links', json={'url': 'https://x.dev', 'name': 'X'})
    assert link.status_code == 201 and link.json()['name'] == 'X'
    assert client.post(f'/api/tasks/{tid}/links', json={'url': 'x.dev'}).status_code == 400
    detail = client.get(f'/api/tasks/{tid}').json()
    assert any(e['kind'] == 'comment' and e['body'] == 'hello' for e in detail['events'])
    assert all(e['actor'] == 'human' for e in detail['events'])
    assert {t['name'] for t in client.get('/api/meta').json()['tags']} >= {'b'}


def test_delete_task(client: TestClient) -> None:
    tid = new_task(client)['id']
    client.post(f'/api/tasks/{tid}/files', files={'file': ('a.txt', b'hi', 'text/plain')})
    assert client.delete(f'/api/tasks/{tid}').status_code == 204
    assert client.get(f'/api/tasks/{tid}').status_code == 404
    assert client.delete(f'/api/tasks/{tid}').status_code == 404


def test_task_context(client: TestClient, board: Board, tmp_path: Path) -> None:
    tid = new_task(client, title='Fix login', project='shop', description='Users cannot log in')['id']
    ctx = client.get(f'/api/tasks/{tid}/context').json()
    assert 'Fix login' in ctx['brief'] and 'Users cannot log in' in ctx['brief']
    assert ctx['dir'] == '' and ctx['commands']['claude'].startswith('claude "Work on Tandem task')
    repo = tmp_path / 'my repo'
    repo.mkdir()
    board.link_dir(str(repo), 'shop')
    ctx = client.get(f'/api/tasks/{tid}/context').json()
    assert ctx['dir'] == str(repo) and ctx['commands']['codex'].startswith("cd '")


# ---------- artifacts ----------


def test_artifact_kinds_and_sandbox(client: TestClient, board: Board) -> None:
    tid = new_task(client)['id']
    page = b'<html><script>alert(1)</script></html>'
    art = client.post(f'/api/tasks/{tid}/files', files={'file': ('report.html', page, 'text/html')}).json()
    raw = client.get(f'/api/artifacts/{art["id"]}/raw')
    assert raw.content == page and raw.headers['content-type'].startswith('text/html')
    assert raw.headers['content-security-policy'] == 'sandbox'
    assert raw.headers['x-content-type-options'] == 'nosniff'
    assert raw.headers['content-disposition'].startswith('inline')
    down = client.get(f'/api/artifacts/{art["id"]}/raw', params={'download': True})
    assert (
        down.headers['content-disposition'].startswith('attachment')
        and 'report.html' in down.headers['content-disposition']
    )

    text = board.add_text(tid, 'notes.md', '# Notes', 'agent', 'claude')
    raw = client.get(f'/api/artifacts/{text["id"]}/raw')
    assert raw.text == '# Notes' and raw.headers['content-type'].startswith('text/plain')
    assert raw.headers['content-security-policy'] == 'sandbox'

    link = client.post(f'/api/tasks/{tid}/links', json={'url': 'https://x.dev'}).json()
    assert client.get(f'/api/artifacts/{link["id"]}/raw').status_code == 400

    board.artifact_path(board.artifact(art['id'])).unlink()
    assert client.get(f'/api/artifacts/{art["id"]}/raw').status_code == 404
    assert client.get('/api/artifacts/999/raw').status_code == 404


def test_board_cover_and_project_agent(client: TestClient, board: Board) -> None:
    tid = new_task(client, project='shop', assignee='agent')['id']
    board.update_project_settings('shop', {'cli': 'codex'})
    assert client.get('/api/projects').json()[0]['cli'] == 'codex'
    other = new_task(client, project='blog')['id']
    board.add_file(tid, b'first', 'old.jpg', 'human', 'me')
    cover = board.add_file(tid, b'second', 'new.png', 'human', 'me')
    board.add_file(tid, b'notes', 'notes.txt', 'human', 'me')
    tasks = client.get('/api/tasks?inbox=1').json()
    assert {t['id']: t['cover_id'] for t in tasks} == {tid: cover['id'], other: None}


def test_upload_guesses_mime(client: TestClient) -> None:
    tid = new_task(client)['id']
    art = client.post(f'/api/tasks/{tid}/files', files={'file': ('shot.png', b'\x89PNG', 'application/octet-stream')})
    assert art.status_code == 201 and art.json()['mime'] == 'image/png'
    assert client.post('/api/tasks/999/files', files={'file': ('a.txt', b'x', 'text/plain')}).status_code == 404


# ---------- projects and epics ----------


def test_projects_overview_and_rename(client: TestClient) -> None:
    new_task(client, project='old')
    new_task(client, project='old')
    assert any(p['name'] == 'old' for p in client.get('/api/projects').json())
    assert client.post('/api/projects/rename', json={'old': 'old', 'new': 'new'}).json() == {'moved': 2}
    assert {t['project'] for t in client.get('/api/tasks').json()} == {'new'}


def test_epic_with_project_and_board_toggle(client: TestClient) -> None:
    e = client.post('/api/epics', json={'title': 'Goal', 'project': 'demo', 'tasks_hidden': True}).json()
    assert e['project'] == 'demo' and e['tasks_hidden'] == 1
    t = client.post('/api/tasks', json={'title': 'x', 'epic_id': e['id']}).json()
    assert t['hidden'] == 1
    client.post(f'/api/epics/{e["id"]}/board', json={'show': True})
    assert client.get(f'/api/tasks/{t["id"]}').json()['task']['hidden'] == 0


def test_epic_crud(client: TestClient) -> None:
    e = client.post('/api/epics', json={'title': 'Goal', 'project': 'demo'}).json()
    new_task(client, epic_id=e['id'])
    assert [x['id'] for x in client.get('/api/epics', params={'project': 'demo'}).json()] == [e['id']]
    assert client.get('/api/epics', params={'project': 'other'}).json() == []
    detail = client.get(f'/api/epics/{e["id"]}').json()
    assert detail['epic']['title'] == 'Goal' and len(detail['tasks']) == 1
    assert client.patch(f'/api/epics/{e["id"]}', json={'status': 'closed', 'title': 'G2'}).json()['status'] == 'closed'
    assert client.patch(f'/api/epics/{e["id"]}', json={'status': 'weird'}).status_code == 400
    assert client.post(f'/api/epics/{e["id"]}/tags', json={'add': ['q1']}).json()['tags'] == ['q1']
    assert client.delete(f'/api/epics/{e["id"]}').status_code == 204
    assert client.get(f'/api/epics/{e["id"]}').status_code == 404


# ---------- settings and setup ----------


def test_settings(client: TestClient) -> None:
    s = client.get('/api/settings').json()
    assert s['onboarded'] is False and s['columns'][0]['id'] == 'backlog'
    s = client.patch('/api/settings', json={'onboarded': True, 'agent': {'max_parallel': 3}}).json()
    assert s['onboarded'] is True and s['agent']['max_parallel'] == 3
    assert client.get('/api/settings').json()['agent']['max_parallel'] == 3


def test_settings_remove_column_needs_moves(client: TestClient) -> None:
    tid = new_task(client, status='blocked')['id']
    r = client.patch('/api/settings', json={'columns': TEMPLATES['simple']})
    assert r.status_code == 400 and 'blocked' in r.json()['detail']
    r = client.patch('/api/settings', json={'columns': TEMPLATES['simple'], 'moves': {'blocked': 'todo'}})
    assert r.status_code == 200 and [c['id'] for c in r.json()['columns']] == ['todo', 'in_progress', 'done']
    assert client.get(f'/api/tasks/{tid}').json()['task']['status'] == 'todo'


def test_project_settings(client: TestClient, board: Board, tmp_path: Path) -> None:
    s = client.get('/api/project-settings', params={'project': 'shop'}).json()
    assert s['dir'] == '' and s['detected'] == {'work': '', 'review': '', 'rework': '', 'prioritize': ''}
    repo = tmp_path / 'repo'
    (repo / '.tandem').mkdir(parents=True)
    (repo / '.tandem' / 'work.md').write_text('rules')
    (repo / 'REVIEW.md').write_text('review rules')
    board.link_dir(str(repo), 'shop')
    s = client.get('/api/project-settings', params={'project': 'shop'}).json()
    assert s['dir'] == str(repo)
    assert s['detected'] == {'work': '.tandem/work.md', 'review': 'REVIEW.md', 'rework': '', 'prioritize': ''}

    s = client.patch(
        '/api/project-settings', params={'project': 'shop'}, json={'rules': {'rework': '/fix-review'}}
    ).json()
    assert s['rules']['rework'] == '/fix-review'
    s = client.get('/api/project-settings', params={'project': 'shop'}).json()
    assert s['detected']['rework'] == '/fix-review'
    assert client.patch('/api/project-settings', params={'project': 'shop'}, json={'cli': 'gpt'}).status_code == 400
    assert client.get('/api/project-settings').status_code == 422


def test_project_columns(client: TestClient) -> None:
    r = client.patch('/api/settings', json={'columns': TEMPLATES['simple'], 'project': 'shop'})
    assert r.status_code == 200 and r.json()['columns'][0]['id'] == 'backlog'  # the board columns stay
    meta = client.get('/api/meta').json()
    assert [c['id'] for c in meta['project_statuses']['shop']] == ['todo', 'in_progress', 'done']
    assert meta['project_statuses']['shop'][0]['label'] == 'To do'
    assert new_task(client, project='shop')['status'] == 'todo'
    shop = next(p for p in client.get('/api/projects').json() if p['name'] == 'shop')
    assert shop['own_columns'] is True and list(shop['counts']) == ['todo', 'in_progress', 'done']
    assert client.delete('/api/project-columns', params={'project': 'shop'}).json() == {'ok': True}
    assert client.get('/api/meta').json()['project_statuses'] == {}
    r = client.patch('/api/settings', json={'columns': TEMPLATES['simple'], 'project': 'shop', 'all_projects': True})
    assert r.status_code == 400


def test_setup_preview_and_setup(client: TestClient) -> None:
    cols = client.get('/api/setup/preview', params={'mode': 'ai', 'review': True, 'rework': True}).json()
    ids = [c['id'] for c in cols]
    assert 'ai_review' in ids and 'rework' in ids and all(c['label'] for c in cols)
    assert client.get('/api/setup/preview', params={'mode': 'nope'}).status_code == 400

    new_task(client, status='blocked')
    s = client.post('/api/setup', json={'mode': 'simple', 'agent': 'codex', 'sessions': 'terminal'}).json()
    assert [c['id'] for c in s['columns']] == ['todo', 'in_progress', 'done']
    assert s['onboarded'] is True and s['agent']['cli'] == 'codex' and s['agent']['sessions'] == 'terminal'
    assert client.get('/api/tasks').json()[0]['status'] == 'todo'  # the removed column's task was moved
    assert client.post('/api/setup', json={'mode': 'nope'}).status_code in (400, 422)


def test_agent_command_is_checked_and_saved_by_the_setup(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code started through an alias: the onboarding checks the command the alias runs and keeps it."""
    monkeypatch.delenv('TANDEM_CLAUDE_BIN', raising=False)
    monkeypatch.setenv('PATH', str(tmp_path / 'empty'))
    wrapper = tmp_path / ('claude.exe' if sys.platform == 'win32' else 'claude')
    wrapper.write_text('')
    wrapper.chmod(0o755)
    assert client.get('/api/meta').json()['agents_installed'] == []
    missing = client.get('/api/agents/check', params={'cli': 'claude', 'command': '/nowhere/claude'}).json()
    assert missing['available'] is False and missing['program'] == '/nowhere/claude'
    found = client.get('/api/agents/check', params={'cli': 'claude', 'command': str(wrapper)}).json()
    assert found['available'] is True
    assert client.get('/api/agents/check', params={'cli': 'gpt'}).status_code == 400
    s = client.post('/api/setup', json={'mode': 'ai', 'agent': 'claude', 'commands': {'claude': str(wrapper)}}).json()
    assert s['agent']['commands']['claude'] == str(wrapper)
    meta = client.get('/api/meta').json()
    assert meta['agents_installed'] == ['claude'] and meta['agent_available'] is True
    tid = new_task(client, title='x')['id']
    assert client.get(f'/api/tasks/{tid}/context').json()['commands']['claude'].startswith(f'{wrapper} "Work on')
    monkeypatch.setenv('TANDEM_CLAUDE_BIN', 'my-claude')
    assert client.get(f'/api/tasks/{tid}/context').json()['commands']['claude'].startswith('my-claude "Work on')


def test_rank(client: TestClient) -> None:
    a, b, c = (new_task(client, title=t)['id'] for t in 'abc')
    assert client.post('/api/rank', json={'ids': [c, a]}).json() == {'ok': True}
    assert [t['id'] for t in client.get('/api/tasks', params={'status': 'todo'}).json()] == [c, a, b]
    assert client.post('/api/rank', json={'ids': [999]}).status_code == 404


# ---------- agent sessions ----------


def test_runs_list_get_clear(client: TestClient, board: Board) -> None:
    tid = new_task(client)['id']
    done = board.create_run('work', task_id=tid, prompt='secret prompt', cli='claude', session_id='s1', cwd='/w')
    board.update_run(done['id'], status='done')
    queued = board.create_run('review', task_id=tid)
    other = board.create_run('prioritize')
    runs = client.get('/api/runs').json()
    assert [r['id'] for r in runs] == [other['id'], queued['id'], done['id']]
    assert all('prompt' not in r and 'resume' in r for r in runs)
    assert [r['id'] for r in client.get('/api/runs', params={'task': tid}).json()] == [queued['id'], done['id']]
    assert len(client.get('/api/runs', params={'limit': 1}).json()) == 1

    one = client.get(f'/api/runs/{done["id"]}').json()
    assert 'prompt' not in one and 's1' in one['resume']
    assert client.get('/api/runs/999').status_code == 404

    assert client.post('/api/runs/clear').json() == {'cleared': 1}
    tray = client.get('/api/runs', params={'tray': True}).json()
    assert done['id'] not in [r['id'] for r in tray] and queued['id'] in [r['id'] for r in tray]
    assert done['id'] in [r['id'] for r in client.get('/api/runs', params={'task': tid}).json()]


def test_agents_keep_live_sessions_outside_history_limit(client: TestClient, board: Board) -> None:
    active = board.create_run('work', project='shop')
    board.update_run(active['id'], status='running')
    queued = board.create_run('review', project='shop')
    board.create_run('work', project='blog')
    for _ in range(2):
        finished = board.create_run('review', project='shop')
        board.update_run(finished['id'], status='done')
    params = {'tray': 1, 'limit': 1, 'project': 'shop'}
    runs = client.get('/api/runs', params=params).json()
    assert [r['id'] for r in runs] == [finished['id'], queued['id'], active['id']]
    client.post('/api/runs/clear?project=shop')
    assert [r['id'] for r in client.get('/api/runs', params=params).json()] == [queued['id'], active['id']]


def test_run_log(client: TestClient, board: Board, tmp_path: Path) -> None:
    run = board.create_run('work', cli='claude')
    assert client.get(f'/api/runs/{run["id"]}/log').text == ''  # no log yet
    log = tmp_path / 'run.log'
    events = [
        {'type': 'system', 'subtype': 'init', 'model': 'opus', 'cwd': '/w'},
        {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Looking at the code'}]}},
        {'type': 'result', 'is_error': False, 'total_cost_usd': 0.5},
    ]
    log.write_text('\n'.join(json.dumps(e) for e in events) + '\ncrash on stderr\n', encoding='utf-8')
    board.update_run(run['id'], log_path=str(log))
    raw = client.get(f'/api/runs/{run["id"]}/log')
    assert raw.text == log.read_text() and raw.headers['content-security-policy'] == 'sandbox'
    pretty = client.get(f'/api/runs/{run["id"]}/log', params={'pretty': True}).text
    assert 'Looking at the code' in pretty and '$0.50' in pretty and 'crash on stderr' in pretty
    assert '"type"' not in pretty
    assert client.get('/api/runs/999/log').status_code == 404


def test_run_log_keeps_the_tail(client: TestClient, board: Board, tmp_path: Path) -> None:
    log = tmp_path / 'big.log'
    line = json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'x' * 90}]}})
    log.write_text((line + '\n') * 5000 + 'LAST LINE\n', encoding='utf-8')
    run = board.create_run('work', cli='claude', log_path=str(log))
    raw = client.get(f'/api/runs/{run["id"]}/log').text
    assert len(raw) == 400_000 and raw.endswith('LAST LINE\n')
    pretty = client.get(f'/api/runs/{run["id"]}/log', params={'pretty': True}).text
    assert pretty.endswith('LAST LINE') and '{' not in pretty  # the cut first line is dropped, not shown raw


def test_open_run_terminal(client: TestClient, board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    from tandemboard import server

    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(server.terminal, 'open_window', lambda cmd, term: opened.append((cmd, term)) or True)
    run = board.create_run('work')
    r = client.post(f'/api/runs/{run["id"]}/terminal').json()
    assert r['opened'] is True and f'run {run["id"]} --follow' in r['command']
    assert opened == [(r['command'], 'auto')]
    assert client.post('/api/runs/999/terminal').status_code == 404
    assert len(opened) == 1


def test_cancel_run(client: TestClient, board: Board) -> None:
    run = board.create_run('work')
    assert client.post(f'/api/runs/{run["id"]}/cancel').json()['status'] == 'cancelled'
    assert client.post(f'/api/runs/{run["id"]}/cancel').json()['status'] == 'cancelled'  # finished: nothing to do
    assert client.post('/api/runs/999/cancel').status_code == 404


def test_prioritize(client: TestClient) -> None:
    r = client.post('/api/prioritize', json={'project': 'shop', 'extra': ' bugs first '})
    assert r.status_code == 201
    run = r.json()
    assert (run['kind'], run['column_id'], run['extra'], run['status']) == (
        'prioritize',
        'backlog',
        'bugs first',
        'queued',
    )
    assert client.post('/api/prioritize', json={'project': 'shop'}).status_code == 400  # already running
    assert client.post('/api/prioritize', json={'project': 'blog', 'column': 'todo'}).json()['column_id'] == 'todo'
    assert client.post('/api/prioritize', json={'project': 'x', 'column': 'nope'}).status_code == 400
    client.patch('/api/settings', json={'features': {'prioritize': False}})
    assert client.post('/api/prioritize', json={'project': 'other'}).status_code == 400


def test_start_job(client: TestClient) -> None:
    tid = new_task(client)['id']
    r = client.post(f'/api/tasks/{tid}/job')
    assert r.status_code == 400 and 'todo' in r.json()['detail']  # the classic board has no agent jobs
    client.patch('/api/settings', json={'columns': TEMPLATES['ai_review']})
    client.post(f'/api/tasks/{tid}/move', json={'status': 'ai_review'})
    r = client.post(f'/api/tasks/{tid}/job')
    assert r.status_code == 201 and r.json()['kind'] == 'review' and r.json()['task_id'] == tid
    assert client.post(f'/api/tasks/{tid}/job').status_code == 400  # one session per task
    assert client.post('/api/tasks/999/job').status_code == 404


# ---------- attention: what agents handed to the human ----------


def inbox(client: TestClient) -> dict[int, dict[str, str]]:
    tasks = client.get('/api/tasks?inbox=1').json()
    return {t['id']: t['inbox'] for t in tasks if 'inbox' in t}


def test_inbox_uses_project_workflows_and_current_assignments(client: TestClient, board: Board) -> None:
    assert inbox(client) == {}
    board.update_settings({'columns': TEMPLATES['ai_review']}, project='shop')
    new_task(client, project='shop', status='ai_review', assignee='human')
    new_task(client, status='done', assignee='human')
    new_task(client, status='blocked', hidden=True)
    new_task(client, status='todo', assignee='agent')
    ready = new_task(client, project='shop', status='human_review', assignee='agent')
    mine = new_task(client, project='blog', status='todo', assignee='human')
    stuck = new_task(client, status='in_progress')
    board.comment(stuck['id'], 'Missing access', 'agent', 'codex')
    board.update_task(stuck['id'], 'agent', 'codex', assignee='human')
    items = inbox(client)
    assert {i: x['kind'] for i, x in items.items()} == {
        ready['id']: 'review',
        mine['id']: 'assigned',
        stuck['id']: 'assigned',
    }
    assert items[stuck['id']]['note'] == 'Missing access'
    assert all('inbox' not in t for t in client.get('/api/tasks').json())
    board.update_task(stuck['id'], 'human', 'me', assignee='agent')
    board.move(ready['id'], 'done', 'human', 'me')
    board.move(mine['id'], 'in_progress', 'human', 'me')
    assert inbox(client) == {}


def test_inbox_uses_the_role_in_each_project_for_the_same_status(client: TestClient, board: Board) -> None:
    cols = [
        dict(c, job='custom', next='blocked', instructions='Check spelling') if c['id'] == 'review' else c
        for c in TEMPLATES['classic']
    ]
    board.update_settings({'columns': cols}, project='auto')
    new_task(client, project='auto', status='review')
    manual = new_task(client, project='manual', status='review')
    assert list(inbox(client)) == [manual['id']]


def test_inbox_reopens_without_losing_history(
    client: TestClient, board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = new_task(client)['id']
    monkeypatch.setattr('tandemboard.db.now', lambda: '2026-01-01T10:00:00+00:00')
    board.move(tid, 'blocked', 'agent', 'codex', note='Which branch?')
    monkeypatch.setattr('tandemboard.db.now', lambda: '2026-01-03T10:00:00+00:00')
    board.update_task(tid, 'agent', 'codex', assignee='human')
    board.comment(tid, 'Checking', 'human', 'me')
    assert inbox(client) == {tid: {'kind': 'question', 'since': '2026-01-01T10:00:00+00:00', 'note': 'Which branch?'}}
    board.move(tid, 'in_progress', 'human', 'me')
    assert inbox(client) == {}
    board.move(tid, 'blocked', 'agent', 'codex', note='Missing file')
    assert inbox(client) == {tid: {'kind': 'blocked', 'since': '2026-01-03T10:00:00+00:00', 'note': 'Missing file'}}
    board.move(tid, 'done', 'human', 'me')
    assert inbox(client) == {}
    assert [e['body'] for e in board.detail(tid)['events'] if e['body']] == [
        'Which branch?',
        'Checking',
        'Missing file',
    ]


def test_inbox_review_dispute_and_hand_back_in_place(client: TestClient, board: Board) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    tid = new_task(client, status='ai_review')['id']
    board.move(tid, 'rework', 'agent', 'claude', note='Fix typo', data={'verdict': 'changes'})
    assert inbox(client) == {}
    board.move(tid, 'blocked', 'agent', 'tandem', note='Round limit reached')
    board.update_task(tid, 'agent', 'tandem', assignee='human')
    assert inbox(client)[tid]['kind'] == 'dispute'
    assert 'Fix typo' in inbox(client)[tid]['note']
    board.move(tid, 'ai_review', 'human', 'me')
    assert inbox(client) == {}
    board.update_task(tid, 'human', 'me', assignee='agent')
    board.comment(tid, 'Can you check this?', 'agent', 'tandem')
    board.update_task(tid, 'agent', 'tandem', assignee='human')
    assert inbox(client)[tid]['kind'] == 'question'


def test_inbox_question_during_rework_is_not_a_dispute(client: TestClient, board: Board) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    tid = new_task(client, status='ai_review')['id']
    board.move(tid, 'rework', 'agent', 'claude', note='Fix typo', data={'verdict': 'changes'})
    board.log_event(tid, 'run', 'agent', 'tandem', data={'job': 'rework', 'state': 'running'})
    board.comment(tid, 'Which file?', 'agent', 'codex')
    board.move(tid, 'blocked', 'agent', 'codex')
    assert inbox(client)[tid]['kind'] == 'question'
    assert inbox(client)[tid]['note'] == 'Which file?'


def test_attention(client: TestClient, board: Board) -> None:
    assert client.get('/api/attention').json() == {'last': 0, 'items': []}
    blocked = new_task(client, title='Stuck', project='shop')['id']
    review = new_task(client, title='Ready')['id']
    moved_on = new_task(client, title='Moved on')['id']
    human = new_task(client, title='Mine')['id']
    working = new_task(client, title='Working')['id']
    last = client.get('/api/attention').json()['last']
    assert client.get('/api/attention', params={'after': last}).json()['items'] == []

    board.move(blocked, 'blocked', 'agent', 'claude', note='need a token')
    board.move(review, 'review', 'agent', 'claude')
    board.move(moved_on, 'blocked', 'agent', 'claude')
    board.move(moved_on, 'todo', 'human', 'h')
    board.move(human, 'blocked', 'human', 'h')
    board.move(working, 'in_progress', 'agent', 'claude')
    att = client.get('/api/attention', params={'after': last}).json()
    assert att['last'] > last
    items = {i['task_id']: i for i in att['items']}
    assert set(items) == {blocked, review}
    assert items[blocked]['note'] == 'need a token' and items[blocked]['project'] == 'shop'
    assert items[blocked]['label'] and items[blocked]['status'] == 'blocked'

    client.delete(f'/api/tasks/{review}')
    assert [i['task_id'] for i in client.get('/api/attention', params={'after': last}).json()['items']] == [blocked]
    assert client.get('/api/attention', params={'after': att['last'] + 100}).json()['items'] == []
    assert client.get('/api/attention', params={'after': att['last']}).json()['items'] == []


def test_attention_ignores_review_columns_with_a_job(client: TestClient, board: Board) -> None:
    client.patch('/api/settings', json={'columns': TEMPLATES['ai_review']})
    a = new_task(client)['id']
    b = new_task(client)['id']
    last = client.get('/api/attention').json()['last']
    board.move(a, 'ai_review', 'agent', 'claude')  # the AI reviewer takes it, not the human
    board.move(b, 'human_review', 'agent', 'claude')
    assert [i['task_id'] for i in client.get('/api/attention', params={'after': last}).json()['items']] == [b]


# ---------- every route is covered ----------


def test_every_route_has_a_test() -> None:
    """A new route must get a test here: this list is the checklist."""
    from fastapi.routing import APIRoute

    from tandemboard import server

    tested = {
        ('GET', '/'),
        ('GET', '/api/meta'),
        ('GET', '/api/tasks'),
        ('POST', '/api/tasks'),
        ('GET', '/api/tasks/{task_id}'),
        ('GET', '/api/tasks/{task_id}/context'),
        ('PATCH', '/api/tasks/{task_id}'),
        ('DELETE', '/api/tasks/{task_id}'),
        ('POST', '/api/tasks/{task_id}/move'),
        ('POST', '/api/tasks/{task_id}/tags'),
        ('POST', '/api/tasks/{task_id}/comments'),
        ('POST', '/api/tasks/{task_id}/files'),
        ('POST', '/api/tasks/{task_id}/links'),
        ('POST', '/api/tasks/{task_id}/job'),
        ('POST', '/api/permissions'),  # tests/test_permissions.py
        ('GET', '/api/projects'),
        ('POST', '/api/projects/rename'),
        ('GET', '/api/epics'),
        ('POST', '/api/epics'),
        ('GET', '/api/epics/{epic_id}'),
        ('PATCH', '/api/epics/{epic_id}'),
        ('POST', '/api/epics/{epic_id}/tags'),
        ('POST', '/api/epics/{epic_id}/board'),
        ('DELETE', '/api/epics/{epic_id}'),
        ('GET', '/api/artifacts/{artifact_id}/raw'),
        ('GET', '/api/settings'),
        ('PATCH', '/api/settings'),
        ('GET', '/api/project-settings'),
        ('PATCH', '/api/project-settings'),
        ('DELETE', '/api/project-columns'),
        ('POST', '/api/rank'),
        ('GET', '/api/runs'),
        ('POST', '/api/runs/clear'),
        ('GET', '/api/runs/{run_id}'),
        ('GET', '/api/runs/{run_id}/log'),
        ('POST', '/api/runs/{run_id}/terminal'),
        ('POST', '/api/runs/{run_id}/cancel'),
        ('GET', '/api/stop'),
        ('POST', '/api/stop'),
        ('POST', '/api/resume'),
        ('GET', '/api/attention'),
        ('POST', '/api/prioritize'),
        ('GET', '/api/setup/preview'),
        ('POST', '/api/setup'),
        ('GET', '/api/agents/check'),
    }
    routes = {(m, r.path) for r in server.app.routes if isinstance(r, APIRoute) for m in r.methods}
    assert routes - tested == set(), 'add tests for the new routes and list them here'
    assert tested - routes == set(), 'these routes are gone: remove them and their tests from the list'


def test_stop_all_counts_then_pauses_and_resumes(client: TestClient, board: Board) -> None:
    t = new_task(client, project='shop')
    board.create_run('work', task_id=t['id'], project='shop', column_id='in_progress')
    board.create_run('prioritize', project='blog', column_id='backlog')
    preview = client.get('/api/stop', params={'project': 'shop'}).json()
    assert preview['board']['queued'] == 2 and preview['project']['queued'] == 1
    assert preview['board']['projects'] == {'shop': 1, 'blog': 1}
    r = client.post('/api/stop', json={'project': 'shop'}).json()
    assert r['stopped'] == [] and r['queued'] == 1 and r['paused']['projects'] == ['shop']
    assert client.get('/api/stop').json()['project'] is None
    r = client.post('/api/stop', json={}).json()
    assert r['paused']['board'] and r['queued'] == 2
    assert client.post('/api/resume', json={}).json()['paused'] == {'board': False, 'projects': [], 'at': ''}


def test_task_agent_cli(client: TestClient) -> None:
    t = client.post('/api/tasks', json={'title': 'a', 'cli': 'codex'}).json()
    assert t['cli'] == 'codex'
    assert client.patch(f'/api/tasks/{t["id"]}', json={'cli': ''}).json()['cli'] == ''
    assert client.patch(f'/api/tasks/{t["id"]}', json={'cli': 'gpt'}).status_code == 400
