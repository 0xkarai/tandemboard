import io
import json
import os
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tandemboard import live
from tandemboard.agents import Claude
from tandemboard.db import Board
from tandemboard.runner import Runner
from tandemboard.workflow import TEMPLATES, is_terminal_path, normalize_terminal

CLAUDE_STREAM = [
    {'type': 'system', 'subtype': 'init', 'model': 'haiku', 'cwd': '/r'},
    {
        'type': 'assistant',
        'message': {
            'content': [
                {'type': 'text', 'text': 'Reading the diff'},
                {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'git diff main'}},
                {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'app.py'}},
            ]
        },
    },
    {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': 'denied', 'is_error': True}]}},
    {'type': 'result', 'result': 'Approved', 'total_cost_usd': 0.05, 'is_error': False},
]


def test_pretty_claude_stream_shows_what_matters() -> None:
    text = live.pretty('claude', '\n'.join(json.dumps(e) for e in CLAUDE_STREAM) + '\nplain stderr line')
    lines = text.splitlines()
    assert lines[0].endswith('haiku · /r')
    assert lines[1:5] == ['Reading the diff', '$ git diff main', '▸ Read app.py', '  ✗ denied']
    assert '$0.05' in lines[5] and lines[6] == 'plain stderr line'


def test_pretty_codex_events() -> None:
    events = [
        {'type': 'thread.started', 'thread_id': 'th'},
        {'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'pytest'}},
        {'type': 'item.completed', 'item': {'type': 'command_execution', 'exit_code': 1, 'aggregated_output': 'E1'}},
        {'type': 'item.completed', 'item': {'type': 'file_change', 'changes': [{'path': 'a.py', 'kind': 'update'}]}},
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'fixed'}},
        {'type': 'turn.failed', 'error': {'message': 'quota'}},
    ]
    text = live.pretty('codex', '\n'.join(json.dumps(e) for e in events))
    assert text.splitlines()[1:] == ['$ pytest', '  ✗ exit 1: E1', '▸ update a.py', 'fixed', '✗ quota']


def test_claude_stream_without_result_is_a_failure(tmp_path: Path) -> None:
    log = tmp_path / '1.log'
    log.write_text('\n'.join(json.dumps(e) for e in CLAUDE_STREAM[:3]))
    out = Claude().read(log, 's')
    assert out.is_error
    log.write_text('\n'.join(json.dumps(e) for e in CLAUDE_STREAM))
    out = Claude().read(log, 's')
    assert (out.result, out.is_error, out.cost_usd) == ('Approved', False, 0.05)


def test_follow_prints_a_finished_session(board: Board) -> None:
    run = board.create_run('review', column_id='ai_review')
    log = board.root / 'runs' / f'{run["id"]}.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('\n'.join(json.dumps(e) for e in CLAUDE_STREAM) + '\n')
    board.update_run(run['id'], status='done', log_path=str(log), result='Approved')
    out = io.StringIO()
    live.follow(board, run['id'], out=out, poll=0.01, interactive=False)
    text = out.getvalue()
    assert '$ git diff main' in text and text.rstrip().endswith('Approved')


@pytest.mark.skipif(os.name == 'nt', reason='POSIX shell syntax')
def test_terminal_command_runs_follow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cmd = live.follow_command(7, tmp_path)
    assert cmd.startswith(f'TANDEM_HOME={tmp_path}') and cmd.endswith('run 7 --follow')
    monkeypatch.setenv('TANDEM_TERMINAL', 'myterm -e {cmd}')
    argv = live.terminal_argv('echo hi')
    assert argv == ['/bin/sh', '-c', "myterm -e 'echo hi'"]
    assert live.applescript('say "a\\b"') == '"say \\"a\\\\b\\""'


def queued(board: Board, task_id: int) -> list[dict]:
    return [r for r in board.list_runs(task_id=task_id) if r['status'] == 'queued']


def test_dragging_into_the_work_column_starts_the_agent(board: Board, tmp_path: Path) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review'], 'features': {'agent_jobs': True}})
    cols = board.settings()['columns']
    next(c for c in cols if c['id'] == 'in_progress')['job'] = 'work'
    board.update_settings({'columns': cols})
    runner = Runner(board)
    runner.scan(board.settings())  # cursor
    nobody = board.create_task('nobody', 'human', 'me', status='todo')
    mine = board.create_task('mine', 'human', 'me', status='todo', assignee='human')
    board.move(nobody['id'], 'in_progress', 'human', 'me')
    board.move(mine['id'], 'in_progress', 'human', 'me')
    runner.scan(board.settings())
    assert len(queued(board, nobody['id'])) == 1 and board.get_task(nobody['id'])['assignee'] == 'agent'
    assert queued(board, mine['id']) == []
    board.update_task(mine['id'], 'human', 'me', assignee='agent')  # handing it over starts the agent too
    runner.scan(board.settings())
    assert len(queued(board, mine['id'])) == 1
    runner.scan(board.settings())
    assert len(queued(board, nobody['id'])) == 1  # the runner's own assignment does not queue twice


def test_tray_shows_and_clears_sessions_of_one_project(board: Board) -> None:
    from tandemboard import server

    server.board = board
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    a = board.create_run('review', project='alpha', column_id='ai_review')
    b = board.create_run('review', project='beta', column_id='ai_review')
    none = board.create_run('prioritize', project='', column_id='todo')
    for r in (a, b, none):
        board.update_run(r['id'], status='done')
    ids = lambda q: [r['id'] for r in client.get(f'/api/runs?tray=1{q}').json()]
    assert ids('&project=alpha') == [a['id']]
    assert ids('&project=') == [none['id']]  # "No project"
    assert ids('') == [none['id'], b['id'], a['id']]  # all projects
    assert client.post('/api/runs/clear?project=alpha').json() == {'cleared': 1}
    assert ids('') == [none['id'], b['id']]
    assert client.post('/api/runs/clear').json() == {'cleared': 2}


def test_tray_follows_a_renamed_project(board: Board) -> None:
    from tandemboard import server

    server.board = board
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    run = board.create_run('review', project='alpha', column_id='ai_review')
    board.rename_project('alpha', 'beta')
    assert [r['id'] for r in client.get('/api/runs?tray=1&project=beta').json()] == [run['id']]
    assert client.get('/api/runs?tray=1&project=alpha').json() == []


def test_tray_follows_a_task_moved_to_another_project(board: Board) -> None:
    from tandemboard import server

    server.board = board
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    t = board.create_task('a', 'agent', 'me', project='alpha')
    run = board.create_run('review', task_id=t['id'], project='alpha', column_id='ai_review')
    other = board.create_run('review', project='alpha', column_id='ai_review')
    board.update_task(t['id'], 'human', 'me', project='beta')
    assert [r['id'] for r in client.get('/api/runs?tray=1&project=beta').json()] == [run['id']]
    assert [r['id'] for r in client.get('/api/runs?tray=1&project=alpha').json()] == [other['id']]
    assert board.get_run(run['id'])['project'] == 'beta'  # a queued session starts in the new project


def test_tray_clears_finished_sessions_and_attention_lists_handovers(board: Board) -> None:
    from tandemboard import server

    server.board = board
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    board.update_settings({'columns': TEMPLATES['ai_review']})
    t = board.create_task('a', 'human', 'me', status='ai_review')
    done = board.create_run('review', task_id=t['id'], column_id='ai_review')
    board.update_run(done['id'], status='done')
    active = board.create_run('review', task_id=t['id'], column_id='ai_review')
    assert client.post('/api/runs/clear').json() == {'cleared': 1}
    assert [r['id'] for r in client.get('/api/runs?tray=1').json()] == [active['id']]
    assert len(client.get(f'/api/runs?task={t["id"]}').json()) == 2  # the task keeps its history

    start = client.get('/api/attention').json()['last']
    board.move(t['id'], 'human_review', 'agent', 'claude', note='looks good')
    items = client.get(f'/api/attention?after={start}').json()['items']
    assert [(i['task_id'], i['status']) for i in items] == [(t['id'], 'human_review')]
    board.move(t['id'], 'rework', 'human', 'me')
    board.move(t['id'], 'human_review', 'human', 'me')  # the human's own moves are not news
    last = client.get(f'/api/attention?after={start}').json()['last']
    assert client.get(f'/api/attention?after={last}').json()['items'] == []


def test_windows_command_uses_cmd_syntax(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, 'os', SimpleNamespace(name='nt'))  # only the command syntax, not pathlib
    cmd = live.follow_command(7, tmp_path)
    assert cmd.startswith(f'set "TANDEM_HOME={tmp_path}" && "') and cmd.endswith('run 7 --follow')


def test_warp_opens_its_launch_configuration_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    argv = live.terminal_argv('tandem run 7 --follow', 'warp')
    assert argv is not None and argv[0] == 'open'
    name = argv[1].removeprefix('warp://launch/')
    assert name.startswith('tandem-') and '/' not in name  # Warp rejects paths in the link
    config = (tmp_path / '.warp' / 'launch_configurations' / f'{name}.yaml').read_text(encoding='utf-8')
    assert f'name: {name}\n' in config and 'exec: "tandem run 7 --follow"' in config


def test_iterm_window_comes_forward_and_types_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    argv = live.terminal_argv('tandem run 7 --follow', 'iterm')
    assert argv is not None and argv[:2] == ['osascript', '-e']
    assert 'activate' in argv[2] and 'write text "tandem run 7 --follow"' in argv[2]
    # always a window of our own: after a launch the current window may be a restored session running a program
    assert 'create window with default profile' in argv[2] and 'current window' not in argv[2]
    # a just-launched iTerm opens its startup/restored windows first; ours waits for them so it ends up on top
    assert 'application "iTerm" is running' in argv[2] and '(count of windows) > 0' in argv[2]


def test_ghostty_opens_a_new_window_that_types_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    argv = live.terminal_argv('tandem run 7 --follow "a b"', 'ghostty')
    assert argv is not None and argv[:2] == ['osascript', '-e']
    assert 'tell application "Ghostty"' in argv[2] and 'activate' in argv[2]
    # typed into the human's shell (not run as the window's command), so the window stays open afterwards
    assert 'set initial input of cfg to "tandem run 7 --follow \\"a b\\"" & linefeed' in argv[2]
    assert 'new window with configuration cfg' in argv[2]


def test_ghostty_is_detected_from_the_terminal_the_board_runs_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setenv('TERM_PROGRAM', 'ghostty')
    assert live.detected_terminal() == 'ghostty'
    argv = live.terminal_argv('tandem run 7 --follow')
    assert argv is not None and 'tell application "Ghostty"' in argv[2]


@pytest.mark.skipif(os.name == 'nt', reason='Linux terminals')
def test_ghostty_on_linux_runs_the_command_and_keeps_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(live.shutil, 'which', lambda name: f'/usr/bin/{name}')  # every terminal is installed
    argv = live.terminal_argv('tandem run 7 --follow', 'ghostty')
    assert argv == ['ghostty', '-e', 'sh', '-c', 'tandem run 7 --follow; exec $SHELL']
    monkeypatch.setenv('TERM_PROGRAM', 'ghostty')  # auto: the board was started from Ghostty
    assert live.terminal_argv('tandem run 7 --follow') == argv
    monkeypatch.delenv('TERM_PROGRAM')
    assert live.terminal_argv('tandem run 7 --follow')[0] == 'x-terminal-emulator'  # type: ignore[index]


@pytest.mark.skipif(os.name == 'nt', reason='Linux terminals')
def test_ghostty_chosen_but_missing_on_linux_says_so_and_falls_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(live.shutil, 'which', lambda name: None if name == 'ghostty' else f'/usr/bin/{name}')
    argv = live.terminal_argv('tandem run 7 --follow', 'ghostty')
    assert argv is not None and argv[0] == 'x-terminal-emulator'
    assert 'Ghostty is not installed' in capsys.readouterr().err


def test_osascript_wait_is_short_enough_not_to_stall_the_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, 'terminal_argv', lambda command, terminal='auto': ['osascript', '-e', 'x'])
    waits: list[float] = []

    class Asking:
        returncode = None

        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def communicate(self, timeout: float) -> tuple[str, str]:
            waits.append(timeout)
            raise live.subprocess.TimeoutExpired('osascript', timeout)

    monkeypatch.setattr(live.subprocess, 'Popen', Asking)
    assert live.open_terminal('tandem run 7 --follow', 'iterm') is True  # macOS still asking: treated as opened
    assert waits and waits[0] <= 10


def test_a_failed_osascript_is_not_reported_as_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, 'terminal_argv', lambda command, terminal='auto': ['osascript', '-e', 'x'])

    class Failed:
        returncode = 1

        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def communicate(self, timeout: float) -> tuple[str, str]:
            return '', 'Not authorized to send Apple events to iTerm. (-1743)'

    monkeypatch.setattr(live.subprocess, 'Popen', Failed)
    assert live.open_terminal('tandem run 7 --follow', 'iterm') is False


@pytest.mark.skipif(os.name == 'nt', reason='POSIX paths and shell')
def test_terminal_given_by_the_path_to_its_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, 'platform', 'linux')
    shell = 'tandem run 7 --follow; exec $SHELL'
    for name, args in (('alacritty', ['-e']), ('kitty', []), ('wezterm', ['start', '--'])):
        program = tmp_path / name
        program.write_text('')
        assert live.terminal_argv('tandem run 7 --follow', str(program)) == [str(program), *args, 'sh', '-c', shell]
    monkeypatch.setenv('HOME', str(tmp_path))
    assert live.terminal_argv('tandem run 7 --follow', '~/kitty') == [str(tmp_path / 'kitty'), 'sh', '-c', shell]
    monkeypatch.setenv('TANDEM_TERMINAL', str(tmp_path / 'alacritty'))  # auto: the variable may hold a path too
    assert live.terminal_argv('tandem run 7 --follow')[0] == str(tmp_path / 'alacritty')  # type: ignore[index]
    assert live.terminal_argv('tandem run 7 --follow', str(tmp_path / 'gone')) is None
    assert 'Terminal not found' in capsys.readouterr().err


@pytest.mark.skipif(os.name == 'nt', reason='POSIX paths and shell')
def test_terminal_given_by_the_path_to_a_macos_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    app = tmp_path / 'Alacritty.app'
    (app / 'Contents' / 'MacOS').mkdir(parents=True)
    (app / 'Contents' / 'MacOS' / 'alacritty').write_text('')
    (app / 'Contents' / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'alacritty'}))
    program = str(app / 'Contents' / 'MacOS' / 'alacritty')
    expected = [program, '-e', 'sh', '-c', 'tandem run 7 --follow; exec $SHELL']
    assert live.terminal_argv('tandem run 7 --follow', str(app)) == expected
    assert live.terminal_argv('tandem run 7 --follow', program) == expected
    # the apps the board drives by name stay on AppleScript, wherever they are installed
    argv = live.terminal_argv('tandem run 7 --follow', '/Users/me/Apps/iTerm.app')
    assert argv is not None and argv[0] == 'osascript' and 'tell application "iTerm"' in argv[2]
    argv = live.terminal_argv('tandem run 7 --follow', '/Applications/Ghostty.app/Contents/MacOS/ghostty')
    assert argv is not None and 'tell application "Ghostty"' in argv[2]


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlinks')
def test_link_into_a_macos_app_is_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    # Homebrew's `/opt/homebrew/bin/ghostty` links into Ghostty.app: AppleScript, not `ghostty -e`
    ghostty = tmp_path / 'Ghostty.app' / 'Contents' / 'MacOS' / 'ghostty'
    ghostty.parent.mkdir(parents=True)
    ghostty.write_text('')
    (bin_dir / 'ghostty').symlink_to(ghostty)
    argv = live.terminal_argv('tandem run 7 --follow', str(bin_dir / 'ghostty'))
    assert argv is not None and argv[0] == 'osascript' and 'tell application "Ghostty"' in argv[2]
    # a link into another app runs as it is
    kitty = tmp_path / 'kitty.app' / 'Contents' / 'MacOS' / 'kitty'
    kitty.parent.mkdir(parents=True)
    kitty.write_text('')
    (bin_dir / 'kitty').symlink_to(kitty)
    shell = 'tandem run 7 --follow; exec $SHELL'
    assert live.terminal_argv('tandem run 7 --follow', str(bin_dir / 'kitty')) == [
        str(bin_dir / 'kitty'),
        'sh',
        '-c',
        shell,
    ]


def test_terminal_given_by_its_path_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(live, 'os', SimpleNamespace(name='nt'))  # only the command syntax, not pathlib
    # Windows Terminal takes the command as it is; the others need their own flag, like on Linux
    for name, args in (('alacritty.exe', ['-e']), ('WezTerm.exe', ['start', '--']), ('wt.exe', [])):
        program = tmp_path / name
        program.write_text('')
        argv = live.path_terminal_argv('tandem run 7 --follow', program)
        assert argv == [str(program), *args, 'cmd', '/k', 'tandem run 7 --follow']


def test_rooted_terminal_paths_are_accepted_as_in_the_web_ui() -> None:
    for value in ('/usr/bin/kitty', '\\tools\\wt.exe', '~/bin/wezterm'):
        assert is_terminal_path(value) and normalize_terminal(value) == value
    assert not is_terminal_path('kitty')
