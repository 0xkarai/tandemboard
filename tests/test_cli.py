import json

import pytest

from tandemboard.cli import epic_id, main, mr_label
from tandemboard.config import agent_name
from tandemboard.db import Board


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    main(list(argv))
    return capsys.readouterr().out


def test_full_agent_flow(capsys: pytest.CaptureFixture[str]) -> None:
    assert 'DEM-1 created' in run(capsys, 'add', 'Search works on empty query', '-p', 'demo', '-t', 'api')
    run(capsys, 'move', '1', 'wip', '-m', 'plan')
    run(capsys, 'comment', '1', 'found it')
    run(capsys, 'mr', '1', 'https://github.com/o/r/pull/7')
    run(capsys, 'edit', '1', '--notes-add', 'line 1')
    run(capsys, 'edit', '1', '--notes-add', 'line 2')
    out = run(capsys, 'show', '1')
    assert '[in_progress]' in out and 'PR #7' in out and 'line 1\n  line 2' in out
    tasks = json.loads(run(capsys, 'ls', '--json'))
    assert tasks[0]['tags'] == ['api'] and tasks[0]['project'] == 'demo'


def test_ls_hides_done_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, '--as', 'human', 'add', 'a', '-p', 'x', '-s', 'done')
    assert run(capsys, 'ls') == 'no tasks\n'
    assert 'X-1' in run(capsys, 'ls', '-a')


def test_epics_and_hidden(capsys: pytest.CaptureFixture[str]) -> None:
    assert 'epic X-E1 created' in run(capsys, 'epic', 'add', 'Goal', '--hidden', '-p', 'x')
    run(capsys, 'add', 'a', '-e', 'E-1', '-p', 'x')
    assert '[hidden from the board]' in run(capsys, 'ls')
    run(capsys, 'epic', 'publish', 'E1')
    assert '[hidden from the board]' not in run(capsys, 'ls')
    assert 'done 0/1' in run(capsys, 'epic', 'show', '1')


def test_task_in_epic_takes_its_project(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, 'epic', 'add', 'Goal', '-p', 'x')
    assert 'X-1 created' in run(capsys, 'add', 'a', '-e', 'X-E1')
    with pytest.raises(SystemExit, match='an epic holds only its own project'):
        main(['add', 'b', '-e', 'X-E1', '-p', 'y'])
    run(capsys, 'add', 'c', '-p', 'y')
    with pytest.raises(SystemExit, match='an epic holds only its own project'):
        main(['edit', 'Y-1', '-e', 'X-E1'])


def test_errors_exit_with_message() -> None:
    with pytest.raises(SystemExit, match='task #9 not found'):
        main(['show', '9'])
    with pytest.raises(SystemExit, match='unknown status'):
        main(['add', 'a', '-s', 'nope'])


def test_russian_output(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('TANDEM_LANG', 'ru')
    assert 'X-1 создана' in run(capsys, 'add', 'a', '-p', 'x')
    assert 'К работе (todo)' in run(capsys, 'ls')


def test_guide_in_both_languages(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert 'Working protocol' in run(capsys, 'guide')
    monkeypatch.setenv('TANDEM_LANG', 'ru')
    assert 'Протокол работы' in run(capsys, 'guide')


def test_actor_and_author(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('CLAUDECODE', '1')
    run(capsys, 'add', 'a', '-p', 'x')
    monkeypatch.setenv('TANDEM_HUMAN', 'alex')
    run(capsys, '--as', 'human', 'comment', '1', 'hi')
    events = Board().detail(1)['events']
    assert [(e['actor'], e['author']) for e in events] == [('agent', 'claude'), ('human', 'alex')]


@pytest.mark.parametrize(
    ('env', 'expected'),
    [({}, 'agent'), ({'TANDEM_AUTHOR': 'bot'}, 'bot'), ({'AI_AGENT': 'some-tool_1-2_agent'}, 'some-tool')],
)
def test_agent_name(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: str) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert agent_name() == expected


def test_helpers() -> None:
    assert [epic_id(x) for x in ('E-3', 'e3', '3', 'none')] == [3, 3, 3, 0]
    assert mr_label('https://gitlab.com/g/r/-/merge_requests/42') == '!42'
    assert mr_label('https://example.com/x') == 'MR'


def test_numbers_inside_each_project(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, 'add', 'a', '-p', 'tandemboard')
    run(capsys, 'add', 'b', '-p', 'my-app')
    assert 'TAN-2 created' in run(capsys, 'add', 'c', '-p', 'tandemboard')
    assert 'MA-2 created' in run(capsys, 'add', 'd', '-p', 'my-app')
    assert run(capsys, 'show', 'tan-2').startswith('TAN-2 (#3) [todo] c')
    assert run(capsys, 'show', '#3').startswith('TAN-2 (#3)')
    assert run(capsys, 'comment', 'MA-2', 'hi there').startswith('MA-2: comment added')
    assert 'hi there' in run(capsys, 'show', '4')
    run(capsys, 'epic', 'add', 'Goal', '-p', 'my-app')
    run(capsys, 'edit', 'MA-1', '-e', 'MA-E1')
    assert 'MA-E1 Goal' in run(capsys, 'show', 'MA-1')
    assert 'MA-E1' in run(capsys, 'epic', 'show', 'ma-e1')
    with pytest.raises(SystemExit, match='task TAN-9 not found'):
        main(['show', 'TAN-9'])
    with pytest.raises(SystemExit, match='task ZZ-1 not found'):
        main(['show', 'ZZ-1'])


def test_task_agent(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, 'add', 'a', '-p', 'x', '--agent', 'codex')
    assert 'agent: codex' in run(capsys, 'show', '1') and '(codex)' in run(capsys, 'ls')
    run(capsys, 'edit', '1', '--agent', 'none')
    assert 'agent:' not in run(capsys, 'show', '1')
    run(capsys, 'edit', '1', '--agent', 'claude')
    assert json.loads(run(capsys, 'ls', '--json'))[0]['cli'] == 'claude'
