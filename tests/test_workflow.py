import copy

import pytest

from tandemboard.cli import main
from tandemboard.db import Board
from tandemboard.workflow import TEMPLATES, preset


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
    for target in ('next', 'human_review', 'rework', 'in_progress', 'backlog'):
        with pytest.raises(ValueError, match='needs a verdict'):
            board.move(1, target, 'agent', 'claude')
    with pytest.raises(ValueError, match='only the human closes'):
        board.move(1, 'done', 'agent', 'claude')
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


def test_agent_cannot_close_a_task(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review'], 'features': {'agent_jobs': True}})
    board.create_task('a', 'agent', 'claude', status='ai_review', project='x')
    run(capsys, 'review', '1', 'approve', '-m', 'ok')
    assert board.get_task(1)['status'] == 'human_review'
    for target in ('next', 'done'):  # the reported bug: `tandem move ID next` from human review closed the task
        with pytest.raises(SystemExit, match='only the human closes'):
            main(['move', '1', target, '-m', 'done'])
    assert board.get_task(1)['status'] == 'human_review'
    board.move(1, 'human_review', 'agent', 'claude', note='still waiting')  # a note on the same column is fine
    with pytest.raises(ValueError, match='only the human closes'):
        board.create_task('b', 'agent', 'claude', status='done', project='x')
    assert run(capsys, '--as', 'human', 'move', '1', 'next').strip().endswith('done')  # the human accepts
    assert board.detail(1)['events'][-1]['actor'] == 'human'
    assert board.move(1, 'backlog', 'agent', 'claude')['status'] == 'backlog'  # reopening is not closing


def test_agent_cannot_close_with_a_verdict_or_a_custom_final_column(board: Board) -> None:
    cols = [
        {'id': 'todo', 'role': 'queue', 'next': 'doing'},
        {'id': 'doing', 'role': 'active', 'next': 'check'},
        {'id': 'check', 'role': 'review', 'next': 'stage', 'job': 'review', 'on_changes': 'doing'},
        {'id': 'stage', 'role': 'done', 'next': 'archive'},
        {'id': 'archive', 'role': 'done'},
    ]
    with pytest.raises(ValueError, match='agent step cannot lead to stage'):
        board.update_settings({'columns': cols})
    cols[2]['next'] = 'accept'
    cols.insert(3, {'id': 'accept', 'role': 'review', 'next': 'stage'})
    board.update_settings({'columns': cols, 'features': {'agent_jobs': True}})
    t = board.create_task('a', 'agent', 'claude', status='check')
    assert board.move(t['id'], 'next', 'agent', 'claude', data={'verdict': 'approve'})['status'] == 'accept'
    with pytest.raises(ValueError, match='only the human closes'):
        board.move(t['id'], 'next', 'agent', 'claude', data={'verdict': 'approve'})
    with pytest.raises(ValueError, match='only the human closes'):
        board.create_task('b', 'agent', 'claude', status='archive')
    board.move(t['id'], 'stage', 'human', 'me')
    assert board.move(t['id'], 'next', 'agent', 'claude')['status'] == 'archive'  # already closed by the human


def test_agent_cannot_close_a_task_by_changing_its_project(board: Board) -> None:
    board.update_settings(
        {
            'columns': [
                {'id': 'todo', 'role': 'queue'},
                {'id': 'shipped', 'role': 'done'},
                {'id': 'more', 'role': 'review'},
            ]
        },
        project='b',
    )
    t = board.create_task('t', 'human', 'me', project='b', status='more')
    board.update_settings(
        {'columns': [{'id': 'todo', 'role': 'queue'}, {'id': 'more', 'role': 'done'}]},
        project='c',
    )
    with pytest.raises(ValueError, match='only the human closes'):
        board.update_task(t['id'], 'agent', 'claude', project='c')  # `more` is a done column there
    assert board.update_task(t['id'], 'human', 'me', project='c')['status'] == 'more'


def test_agent_cannot_close_tasks_by_moving_their_epic(board: Board) -> None:
    board.update_settings(
        {
            'columns': [
                {'id': 'todo', 'role': 'queue'},
                {'id': 'shipped', 'role': 'done'},
                {'id': 'more', 'role': 'review'},
            ]
        },
        project='b',
    )
    board.update_settings(
        {'columns': [{'id': 'todo', 'role': 'queue'}, {'id': 'more', 'role': 'done'}]},
        project='c',
    )
    e = board.create_epic('e', project='b')
    t = board.create_task('t', 'human', 'me', project='b', status='more', epic_id=e['id'])
    with pytest.raises(ValueError, match='only the human closes'):
        board.update_epic(e['id'], 'agent', 'claude', project='c')  # `more` is a done column there
    assert board.get_epic(e['id'])['project'] == 'b'  # nothing moved: neither the epic nor its tasks
    assert (board.get_task(t['id'])['project'], board.get_task(t['id'])['status']) == ('b', 'more')
    board.update_epic(e['id'], 'human', 'me', project='c')
    assert (board.get_task(t['id'])['project'], board.get_task(t['id'])['status']) == ('c', 'more')


def test_a_board_session_cannot_act_as_the_human(monkeypatch: pytest.MonkeyPatch) -> None:
    Board().create_task('a', 'human', 'me')
    monkeypatch.setenv('TANDEM_RUN_ID', '7')
    with pytest.raises(SystemExit, match='--as human is not available'):
        main(['--as', 'human', 'move', '1', 'done'])
    assert Board().get_task(1)['status'] == 'todo'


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


def test_simple_mode_with_agent_work_gets_a_review_column(board: Board) -> None:
    board.setup('simple', work=True)
    cols = {c['id']: c for c in board.columns()}
    assert list(cols) == ['todo', 'in_progress', 'review', 'done']
    assert cols['in_progress']['job'] == 'work' and cols['in_progress']['next'] == 'review'
    assert cols['review']['role'] == 'review' and cols['review']['next'] == 'done' and not cols['review']['job']
    # the work session can report by moving on, the human closes the task
    t = board.create_task('a', 'agent', 'me', status='in_progress')
    assert board.move(t['id'], 'next', 'agent', 'claude')['status'] == 'review'
    assert board.move(t['id'], 'next', 'human', 'me')['status'] == 'done'
    assert [c['id'] for c in preset('simple')] == ['todo', 'in_progress', 'done']


def test_agent_step_cannot_lead_to_a_done_column(board: Board) -> None:
    for key in ('next', 'on_changes'):
        cols = copy.deepcopy(TEMPLATES['ai_review'])
        next(c for c in cols if c['id'] == 'ai_review')[key] = 'done'
        with pytest.raises(ValueError, match='agent step cannot lead to done'):
            board.update_settings({'columns': cols})
    cols = copy.deepcopy(TEMPLATES['simple'])
    cols[1]['job'] = 'work'
    with pytest.raises(ValueError, match='only the human closes a task'):
        board.update_settings({'columns': cols})
    cols[1]['job'] = ''  # without an agent step the human may lead straight to done
    board.update_settings({'columns': cols})


def test_init_non_interactive(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('tandemboard.agents.installed', lambda commands=None: ['claude'])
    out = run(capsys, 'init', '--yes', '--mode', 'ai', '--no-rework', '--link', 'shop')
    assert 'ai_review' in out
    board = Board()
    assert board.settings()['onboarded'] and board.project_dirs()[0]['project'] == 'shop'
    assert next(c for c in board.columns() if c['id'] == 'rework')['job'] == ''


# ---------- columns of a project ----------


def test_project_columns_do_not_change_other_projects(board: Board) -> None:
    board.update_settings({'columns': TEMPLATES['simple']}, project='shop')
    assert board.statuses('shop') == ['todo', 'in_progress', 'done']
    assert board.statuses('blog') == ['backlog', 'todo', 'in_progress', 'review', 'blocked', 'done']
    assert board.settings()['columns'] == TEMPLATES['classic'] and list(board.project_columns()) == ['shop']
    shop = board.create_task('a', 'human', 'me', project='shop')
    with pytest.raises(ValueError, match='unknown status'):
        board.move(shop['id'], 'review', 'human', 'me')
    blog = board.create_task('b', 'human', 'me', project='blog', status='review')
    # the board columns change only for projects without columns of their own
    board.update_settings({'columns': TEMPLATES['ai_review']}, moves={'review': 'ai_review'})
    assert 'ai_review' in board.statuses('blog') and board.statuses('shop') == ['todo', 'in_progress', 'done']
    assert board.get_task(blog['id'])['status'] == 'ai_review'


def test_removing_a_project_column_moves_only_its_tasks(board: Board) -> None:
    board.create_task('a', 'human', 'me', project='shop', status='blocked')
    board.create_task('b', 'human', 'me', project='blog', status='blocked')
    with pytest.raises(ValueError, match='still has 1'):
        board.update_settings({'columns': TEMPLATES['simple']}, project='shop')
    board.update_settings({'columns': TEMPLATES['simple']}, moves={'blocked': 'todo'}, project='shop')
    assert board.get_task(1)['status'] == 'todo' and board.get_task(2)['status'] == 'blocked'


def test_all_projects_flag_replaces_project_columns(board: Board) -> None:
    board.update_settings({'columns': TEMPLATES['simple']}, project='shop')
    board.create_task('a', 'human', 'me', project='shop', status='in_progress')
    board.update_settings({'columns': TEMPLATES['ai_review']}, all_projects=True)
    assert board.project_columns() == {} and 'ai_review' in board.statuses('shop')
    with pytest.raises(ValueError, match='either a project or all'):
        board.update_settings({'columns': TEMPLATES['simple']}, project='shop', all_projects=True)


def test_reset_and_moving_tasks_between_flows(board: Board) -> None:
    cols = [{'id': 'todo', 'role': 'queue'}, {'id': 'in_progress', 'role': 'active'}, {'id': 'shipped', 'role': 'done'}]
    board.update_settings({'columns': cols}, project='shop')
    t = board.create_task('a', 'human', 'me', project='shop')
    board.move(t['id'], 'in_progress', 'human', 'me')
    board.move(t['id'], 'shipped', 'human', 'me')
    assert board.done_statuses('shop') == {'shipped'}
    # moved to a project with other columns: a column with the same role
    assert board.update_task(t['id'], 'human', 'me', project='blog')['status'] == 'done'
    t2 = board.create_task('b', 'human', 'me', project='shop', status='shipped')
    board.reset_columns('shop')
    assert board.project_columns() == {} and board.get_task(t2['id'])['status'] == 'done'


def test_moving_an_epic_fits_its_tasks_to_the_new_flow(board: Board) -> None:
    cols = [{'id': 'todo', 'role': 'queue'}, {'id': 'in_progress', 'role': 'active'}, {'id': 'shipped', 'role': 'done'}]
    board.update_settings({'columns': cols}, project='shop')
    epic = board.create_epic('Checkout', project='blog')
    t = board.create_task('a', 'human', 'me', project='blog', status='review', epic_id=epic['id'])
    done = board.create_task('b', 'human', 'me', project='blog', status='done', epic_id=epic['id'])
    board.update_epic(epic['id'], project='shop')
    assert board.get_task(t['id'])['status'] in board.statuses('shop')
    assert board.get_task(done['id'])['status'] == 'shipped'
    event = [e for e in board.detail(done['id'])['events'] if e['kind'] == 'edit'][-1]
    assert event['data']['status'] == {'from': 'done', 'to': 'shipped'}


def test_rename_takes_the_columns_along(board: Board) -> None:
    board.update_settings({'columns': TEMPLATES['simple']}, project='shop')
    board.create_task('a', 'human', 'me', project='shop')
    board.rename_project('shop', 'store')
    assert list(board.project_columns()) == ['store'] and board.statuses('store') == ['todo', 'in_progress', 'done']


def test_setup_for_one_project(board: Board) -> None:
    board.setup('simple', project='shop')
    assert board.statuses('shop') == ['todo', 'in_progress', 'done'] and 'review' in board.statuses()
    board.setup('review', all_projects=True)
    assert board.project_columns() == {}


def test_workflow_command_per_project(capsys: pytest.CaptureFixture[str]) -> None:
    out = run(capsys, 'workflow', 'template', 'simple', '-p', 'shop')
    assert 'shop' in out and 'backlog' not in out
    assert 'backlog' in run(capsys, 'workflow', '-p', 'all')
    assert 'backlog' not in run(capsys, 'statuses', '-p', 'shop')
    run(capsys, 'workflow', 'reset', '-p', 'shop')
    assert Board().project_columns() == {}
    run(capsys, 'workflow', 'template', 'simple', '-p', 'shop')
    run(capsys, 'workflow', 'template', 'ai_review', '--all-projects')
    assert Board().project_columns() == {} and 'ai_review' in Board().statuses('shop')
