import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client() -> TestClient:
    from tandemboard import server
    from tandemboard.db import Board

    server.board = Board()
    return TestClient(server.app, headers={'X-Tandem': '1'})


def test_index_and_meta(client: TestClient) -> None:
    assert '<html' in client.get('/').text
    meta = client.get('/api/meta').json()
    assert [s['id'] for s in meta['statuses']][:2] == ['backlog', 'todo']
    assert meta['lang'] == ''


def test_task_lifecycle_as_human(client: TestClient) -> None:
    r = client.post('/api/tasks', json={'title': 'From the browser', 'tags': ['ui']})
    assert r.status_code == 201
    tid = r.json()['id']
    assert client.post(f'/api/tasks/{tid}/move', json={'status': 'review'}).json()['status'] == 'review'
    assert client.patch(f'/api/tasks/{tid}', json={'mr_url': 'ftp://x'}).status_code == 400
    client.post(f'/api/tasks/{tid}/files', files={'file': ('a.txt', b'hi', 'text/plain')})
    d = client.get(f'/api/tasks/{tid}').json()
    assert d['events'][0]['actor'] == 'human'
    raw = client.get(f'/api/artifacts/{d["artifacts"][0]["id"]}/raw')
    assert raw.text == 'hi' and raw.headers['content-security-policy'] == 'sandbox'
    assert client.get('/api/tasks/999').status_code == 404


def test_epic_with_project_and_board_toggle(client: TestClient) -> None:
    e = client.post('/api/epics', json={'title': 'Goal', 'project': 'demo', 'tasks_hidden': True}).json()
    assert e['project'] == 'demo' and e['tasks_hidden'] == 1
    t = client.post('/api/tasks', json={'title': 'x', 'epic_id': e['id']}).json()
    assert t['hidden'] == 1
    client.post(f'/api/epics/{e["id"]}/board', json={'show': True})
    assert client.get(f'/api/tasks/{t["id"]}').json()['task']['hidden'] == 0
