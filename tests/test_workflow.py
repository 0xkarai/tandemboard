import pytest

from tandemboard.cli import main
from tandemboard.db import Board
from tandemboard.workflow import TEMPLATES


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    main(list(argv))
    return capsys.readouterr().out


def test_default_board_has_classic_columns(board: Board) -> None:
    assert board.statuses() == ['backlog', 'todo', 'in_progress', 'review', 'blocked', 'done']
    assert board.settings()['onboarded'] is False
    assert board.create_task('a', 'human', 'me')['status'] == 'todo'


def test_custom_columns_labels_and_next(board: Board) -> None:
    cols = [
        {'id': 'ideas', 'label': 'Ideas', 'role': 'queue', 'next': 'doing'},
        {'id': 'doing', 'label': 'Doing', 'role': 'active', 'next': 'shipped'},
        {'id': 'shipped', 'label': '', 'role': 'done'},
    ]
    board.update_settings({'columns': cols, 'onboarded': True})
    t = board.create_task('a', 'agent', 'claude')
    assert t['status'] == 'ideas'
    assert board.move(t['id'], 'next', 'agent', 'claude')['status'] == 'doing'
    assert board.status_label('doing') == 'Doing' and board.status_label('shipped') == 'shipped'
    with pytest.raises(ValueError, match='unknown status'):
        board.move(t['id'], 'review', 'agent', 'claude')


def test_removing_a_column_with_tasks_needs_a_move(board: Board) -> None:
    board.create_task('a', 'human', 'me', status='blocked')
    with pytest.raises(ValueError, match='still has 1'):
        board.update_settings({'columns': TEMPLATES['simple']})
    board.update_settings({'columns': TEMPLATES['simple']}, moves={'blocked': 'todo'})
    assert board.get_task(1)['status'] == 'todo'


@pytest.mark.parametrize(
    ('cols', 'message'),
    [
        ([{'id': 'Bad Id', 'role': 'queue'}], 'bad column id'),
        ([{'id': 'a', 'role': 'queue'}], 'done role'),
        ([{'id': 'a', 'role': 'queue', 'next': 'zzz'}, {'id': 'd', 'role': 'done'}], 'unknown column'),
        ([{'id': 'a', 'role': 'queue', 'job': 'review'}, {'id': 'd', 'role': 'done'}], 'job needs'),
        (
            [{'id': 'a', 'role': 'queue'}, {'id': 'r', 'role': 'review', 'job': 'review'}, {'id': 'd', 'role': 'done'}],
            'requested changes',
        ),
    ],
)
def test_invalid_columns_are_rejected(board: Board, cols: list[dict[str, str]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        board.update_settings({'columns': cols})


def test_agent_settings_are_validated(board: Board) -> None:
    assert board.update_settings({'agent': {'model': 'opus', 'max_rounds': 3}})['agent']['max_rounds'] == 3
    with pytest.raises(ValueError):
        board.update_settings({'agent': {'max_parallel': 0}})
    with pytest.raises(ValueError):
        board.update_settings({'agent': {'permission_mode': 'yolo'}})


def test_rank_puts_tasks_on_top_in_order(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    for title in ('a', 'b', 'c', 'd'):
        board.create_task(title, 'human', 'me', status='backlog', project='x')
    run(capsys, 'rank', '3', '1')
    run(capsys, 'why', '3', 'blocks the release')
    order = [t['id'] for t in board.list_tasks(status='backlog')]
    assert order[:2] == [3, 1] and sorted(order[2:]) == [2, 4]
    assert board.get_task(3)['rank_note'] == 'blocks the release'
    board.move(1, 'todo', 'human', 'me')
    assert board.get_task(1)['rank'] is None


def test_review_verdict_follows_column_links(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    board.create_task('a', 'agent', 'claude', status='ai_review', project='x')
    assert 'rework' in run(capsys, 'review', '1', 'changes', '-m', 'fix the null check')
    board.move(1, 'ai_review', 'agent', 'claude')
    run(capsys, 'review', '1', 'approve', '-m', 'good')
    task = board.detail(1)
    assert task['task']['status'] == 'human_review'
    verdicts = [e['data'].get('verdict') for e in task['events'] if e['kind'] == 'status']
    assert verdicts == ['changes', None, 'approve']


def test_agent_cannot_skip_the_review_verdict(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review'], 'features': {'agent_jobs': True}})
    board.create_task('a', 'agent', 'claude', status='ai_review', project='x')
    for target in ('next', 'human_review', 'rework', 'in_progress', 'done', 'backlog'):
        with pytest.raises(ValueError, match='needs a verdict'):
            board.move(1, target, 'agent', 'claude')
    assert board.move(1, 'ai_review', 'agent', 'claude', note='still looking')['status'] == 'ai_review'
    assert board.move(1, 'blocked', 'agent', 'claude')['status'] == 'blocked'  # giving up stays possible
    columns = [dict(c, on_fail='in_progress') if c['id'] == 'ai_review' else c for c in TEMPLATES['ai_review']]
    board.update_settings({'columns': columns})
    board.move(1, 'ai_review', 'human', 'me')
    assert board.move(1, 'in_progress', 'agent', 'claude')['status'] == 'in_progress'  # the column's on_fail
    board.update_settings({'columns': TEMPLATES['ai_review']})
    board.move(1, 'ai_review', 'human', 'me')
    assert board.move(1, 'done', 'agent', 'tandem', check_verdict=False)['status'] == 'done'  # the runner's own move
    board.move(1, 'ai_review', 'human', 'me')
    assert board.move(1, 'next', 'human', 'me')['status'] == 'human_review'  # the human decides freely
    board.move(1, 'ai_review', 'human', 'me')
    run(capsys, 'review', '1', 'changes', '-m', 'rename the helper')
    assert board.get_task(1)['status'] == 'rework'
    assert board.move(1, 'next', 'agent', 'claude')['status'] == 'ai_review'  # rework hands back with a plain move
    board.update_settings({'features': {'agent_jobs': False}})
    assert board.move(1, 'next', 'agent', 'claude')['status'] == 'human_review'  # no AI reviewer on this board


def test_workflow_and_settings_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert 'in_progress' in run(capsys, 'workflow')
    run(capsys, 'workflow', 'template', 'ai_review')
    assert 'ai_review' in run(capsys, 'statuses')
    out = run(capsys, 'settings', 'set', 'agent.model', 'opus')
    assert '"model": "opus"' in out


def test_project_config(capsys: pytest.CaptureFixture[str]) -> None:
    out = run(capsys, 'project', 'config', 'rules.review', '/review-mr', '-p', 'shop')
    assert '"review": "/review-mr"' in out
    assert Board().project_settings('shop')['rules']['review'] == '/review-mr'


def test_setup_presets_and_moves(board: Board) -> None:
    board.create_task('a', 'human', 'me', status='blocked')
    s = board.setup('simple', prioritize=False)
    assert board.statuses() == ['todo', 'in_progress', 'done'] and s['onboarded'] is True
    assert board.get_task(1)['status'] == 'todo'
    board.setup('ai', review=True, rework=False, work=True)
    cols = {c['id']: c for c in board.columns()}
    assert cols['ai_review']['job'] == 'review' and cols['rework']['job'] == '' and cols['in_progress']['job'] == 'work'
    assert board.settings()['features'] == {'prioritize': True, 'agent_jobs': True}


def test_init_non_interactive(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('tandemboard.agents.installed', lambda commands=None: ['claude'])
    out = run(capsys, 'init', '--yes', '--mode', 'ai', '--no-rework', '--link', 'shop')
    assert 'ai_review' in out
    board = Board()
    assert board.settings()['onboarded'] and board.project_dirs()[0]['project'] == 'shop'
    assert next(c for c in board.columns() if c['id'] == 'rework')['job'] == ''
