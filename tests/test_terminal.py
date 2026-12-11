import io
import json
import os
import sys
from pathlib import Path

import pytest

from tandemboard import hooks
from tandemboard.agents import Claude, Codex, Job
from tandemboard.attach import attach
from tandemboard.db import Board
from tandemboard.runner import Runner, launch_file
from tandemboard.terminal import attach_command
from tandemboard.workflow import TEMPLATES, normalize_agent

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='the fake agent is a POSIX script')

FAKE = r"""#!{python}
import os, re, subprocess, sys
prompt = sys.argv[1]
task = re.search(r'task #(\d+)', prompt)
if os.environ.get('FAKE_MODE') != 'quit':
    subprocess.run([sys.executable, '-m', 'tandemboard.cli', 'review', task[1], 'approve', '-m', 'ok'], check=True,
                   stdout=subprocess.DEVNULL)
"""


def test_settings_validate_sessions_and_terminal(board: Board) -> None:
    agent = normalize_agent({'sessions': 'terminal', 'terminal': 'Warp'})
    assert (agent['sessions'], agent['terminal']) == ('terminal', 'warp')
    assert normalize_agent({'terminal': 'Ghostty'})['terminal'] == 'ghostty'
    assert normalize_agent({'terminal': 'kitty -e {cmd}'})['terminal'] == 'kitty -e {cmd}'
    assert normalize_agent({'terminal': '/Applications/kitty.app'})['terminal'] == '/Applications/kitty.app'
    assert normalize_agent({'terminal': ' ~/bin/wezterm '})['terminal'] == '~/bin/wezterm'
    with pytest.raises(ValueError):
        normalize_agent({'terminal': 'kitty'})
    with pytest.raises(ValueError):
        normalize_agent({'terminal': 'bin/kitty'})  # a relative path depends on where the board was started
    with pytest.raises(ValueError):
        normalize_agent({'sessions': 'window'})
    assert board.update_project_settings('shop', {'sessions': 'terminal'})['sessions'] == 'terminal'
    with pytest.raises(ValueError):
        board.update_project_settings('shop', {'sessions': 'tab'})


def test_interactive_argv(tmp_path: Path) -> None:
    job = Job('review', 'Review task #1', 'sys', tmp_path, 'sid', 'n', write=False, budget_usd=5, extra_tools=['X'])
    argv = Claude().argv(job, interactive=True)
    assert argv[1] == 'Review task #1' and '-p' not in argv and '--output-format' not in argv
    assert argv[argv.index('--permission-mode') + 1] == 'default' and '--max-budget-usd' not in argv
    codex = Codex().argv(job, interactive=True)
    assert 'exec' not in codex and 'notify=["tandem", "hook", "codex-turn"]' in codex
    assert codex[-1].endswith('Review task #1')


@pytest.fixture
def terminal_board(board: Board, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Runner, list[str]]:
    script = tmp_path / 'fake-claude'
    script.write_text(FAKE.format(python=sys.executable))
    script.chmod(0o755)
    monkeypatch.setenv('TANDEM_CLAUDE_BIN', str(script))
    monkeypatch.setenv('PYTHONPATH', str(Path(__file__).parent.parent))
    opened: list[str] = []
    monkeypatch.setattr(
        'tandemboard.runner.open_window', lambda cmd, terminal='auto': opened.append(f'{terminal}|{cmd}') or True
    )
    repo = tmp_path / 'repo'
    repo.mkdir()
    board.link_dir(str(repo), 'shop')
    cols = [dict(c) for c in TEMPLATES['ai_review']]
    cols.insert(3, {'id': 'tests', 'role': 'review', 'next': 'ai_review', 'job': 'custom', 'instructions': 'Check'})
    agent = {'sessions': 'terminal', 'terminal': 'warp'}
    board.update_settings({'columns': cols, 'features': {'agent_jobs': True}, 'agent': agent})
    runner = Runner(board)
    runner.tick()
    return runner, opened


def start(board: Board, runner: Runner) -> dict:
    t = board.create_task('a', 'human', 'me', project='shop', status='in_progress')
    board.move(t['id'], 'tests', 'human', 'me')
    runner.tick()
    return board.list_runs(task_id=t['id'])[0]


def test_session_in_a_terminal_window_reports_and_finishes(
    board: Board, terminal_board: tuple[Runner, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    runner, opened = terminal_board
    run = start(board, runner)
    assert run['status'] == 'running' and run['mode'] == 'terminal' and run['pid'] is None
    assert opened == [f'warp|{attach_command(run["id"], board.root)}']
    assert launch_file(board.root, run['id']).is_file()
    runner.tick()  # the window is still opening: the run waits
    assert board.get_run(run['id'])['status'] == 'running'

    assert attach(board, run['id']) == 0
    run = board.get_run(run['id'])
    assert run['status'] == 'done' and not launch_file(board.root, run['id']).exists()
    assert board.get_task(run['task_id'])['status'] == 'ai_review'
    assert 'claude --resume' in capsys.readouterr().out


def test_closing_the_window_before_reporting_hands_the_task_back(
    board: Board, terminal_board: tuple[Runner, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, _ = terminal_board
    monkeypatch.setenv('FAKE_MODE', 'quit')
    run = start(board, runner)
    attach(board, run['id'])
    run = board.get_run(run['id'])
    task = board.get_task(run['task_id'])
    assert run['status'] == 'failed' and 'closed before the agent reported' in run['result']
    assert task['assignee'] == 'human'


def test_stop_hook_finishes_a_terminal_session_without_blocking(
    board: Board, terminal_board: tuple[Runner, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, _ = terminal_board
    run = start(board, runner)
    monkeypatch.setenv('TANDEM_RUN_ID', str(run['id']))
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps({'last_assistant_message': 'still thinking'})))
    assert hooks.stop() is None  # not reported yet: no block, the human is there
    assert board.get_run(run['id'])['status'] == 'running'
    board.move(run['task_id'], 'ai_review', 'agent', 'claude')  # the agent reported
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps({'last_assistant_message': 'Approved'})))
    assert hooks.stop() is None
    run = board.get_run(run['id'])
    assert run['status'] == 'done' and run['result'] == 'Approved'


def test_codex_turn_hook(
    board: Board, terminal_board: tuple[Runner, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, _ = terminal_board
    run = start(board, runner)
    monkeypatch.setenv('TANDEM_RUN_ID', str(run['id']))
    board.move(run['task_id'], 'ai_review', 'agent', 'codex')
    hooks.run('codex-turn', json.dumps({'type': 'agent-turn-complete', 'last-assistant-message': 'Done'}))
    assert board.get_run(run['id'])['result'] == 'Done'


def test_window_that_never_started_fails_after_grace(
    board: Board, terminal_board: tuple[Runner, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, _ = terminal_board
    run = start(board, runner)
    monkeypatch.setattr('tandemboard.runner.TERMINAL_GRACE', -1)
    runner.tick()
    assert board.get_run(run['id'])['status'] == 'failed'
