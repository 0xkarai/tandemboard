"""`tandem init`: the interactive questions and the non-interactive defaults."""

import io
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tandemboard import cli_agents
from tandemboard.cli import main
from tandemboard.db import Board


class OnMac:
    """Stands in for `sys` inside `cli_agents` only: reports macOS, forwards everything else to the real module."""

    platform = 'darwin'

    def __getattr__(self, name: str) -> Any:
        return getattr(sys, name)


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def answers(monkeypatch: pytest.MonkeyPatch, *replies: str) -> list[str]:
    """Feeds the replies to `input()` and returns the questions that were asked."""
    asked: list[str] = []
    it: Iterator[str] = iter(replies)

    def fake_input(prompt: str = '') -> str:
        asked.append(prompt)
        return next(it)

    monkeypatch.setattr('sys.stdin', Tty())
    monkeypatch.setattr('builtins.input', fake_input)
    return asked


def agents_found(monkeypatch: pytest.MonkeyPatch, *found: str) -> None:
    monkeypatch.setattr(cli_agents.agents, 'installed', lambda commands=None: list(found))


def ids(board: Board) -> list[str]:
    return [c['id'] for c in board.columns()]


def test_interactive_defaults_with_claude(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    agents_found(monkeypatch, 'claude')
    asked = answers(monkeypatch, '', '', '', '', '', '')  # Enter everywhere
    main(['init'])
    out = capsys.readouterr().out
    board = Board()
    s = board.settings()
    assert 'ai_review' in ids(board) and 'rework' in ids(board)
    assert s['onboarded'] and s['features'] == {'prioritize': True, 'agent_jobs': True}
    assert s['agent']['cli'] == 'claude' and s['agent']['sessions'] == 'background'
    assert len(asked) == 6  # mode, prioritize, review, rework, work, where sessions run
    assert 'How do you work with tasks?' in out and 'Columns:' in out and 'tandem project link' in out


def test_interactive_simple_without_agent_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    agents_found(monkeypatch, 'claude')
    asked = answers(monkeypatch, '1', 'n', 'n')  # simple mode, no prioritize, no work
    main(['init'])
    board = Board()
    assert ids(board) == ['todo', 'in_progress', 'done']
    assert board.settings()['features'] == {'prioritize': False, 'agent_jobs': False}
    assert len(asked) == 3  # review and rework are not asked outside the AI mode, sessions not without jobs


def test_interactive_picks_agent_and_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    agents_found(monkeypatch, 'claude', 'codex')
    # only cli_agents sees macOS; the real sys.platform stays untouched for the rest of the process
    monkeypatch.setattr(cli_agents, 'sys', OnMac())
    monkeypatch.setattr(cli_agents, 'detected_terminal', lambda: 'iterm')
    # mode: review; agent: codex; prioritize: yes; work: yes; sessions: terminal; terminal: warp
    answers(monkeypatch, '2', '2', 'y', 'д', '2', '4')
    main(['init'])
    s = Board().settings()
    assert s['agent']['cli'] == 'codex' and s['agent']['sessions'] == 'terminal' and s['agent']['terminal'] == 'warp'
    assert 'in_progress' in ids(Board()) and 'ai_review' not in ids(Board())
    assert any(c['job'] == 'work' for c in Board().columns())


def test_invalid_choice_keeps_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    agents_found(monkeypatch, 'claude')
    answers(monkeypatch, '9', 'n', 'y', 'n', 'n', '')
    main(['init'])
    assert 'ai_review' in ids(Board())  # 9 is out of range: the suggested AI mode stays


def test_flags_skip_the_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    agents_found(monkeypatch, 'claude')
    asked = answers(monkeypatch)
    main(
        ['init', '--mode', 'ai', '--review', '--no-rework', '--no-work', '--no-prioritize', '--sessions', 'background']
    )
    assert asked == []
    board = Board()
    assert 'ai_review' in ids(board)
    assert next(c for c in board.columns() if c['id'] == 'rework')['job'] == ''  # the human fixes the comments
    assert board.settings()['features']['prioritize'] is False


def test_yes_without_agents(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    agents_found(monkeypatch)
    asked = answers(monkeypatch)
    main(['init', '-y', '--link', 'shop'])
    out = capsys.readouterr().out
    board = Board()
    assert asked == [] and 'Neither Claude Code nor Codex found' in out
    assert 'review' in ids(board) and 'blocked' in ids(board)  # the review mode without agents
    assert board.settings()['features'] == {'prioritize': False, 'agent_jobs': False}
    assert [d['project'] for d in board.project_dirs()] == ['shop']
    assert 'tandem project link' not in out


@pytest.mark.skipif(sys.platform == 'win32', reason='an executable without an extension')
def test_asks_for_the_command_when_no_agent_is_on_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Claude Code started through an alias is not on PATH: the setup asks for the command the alias runs."""
    monkeypatch.delenv('TANDEM_CLAUDE_BIN', raising=False)
    monkeypatch.delenv('TANDEM_CODEX_BIN', raising=False)
    monkeypatch.setenv('PATH', str(tmp_path / 'empty'))
    wrapper = tmp_path / 'claude'
    wrapper.write_text('#!/bin/sh\n')
    wrapper.chmod(0o755)
    asked = answers(monkeypatch, str(wrapper), '/nowhere/codex', *[''] * 10)
    main(['init'])
    s = Board().settings()
    assert asked[:2] == ['Command for Claude Code: ', 'Command for Codex: ']
    assert s['agent']['commands'] == {'claude': str(wrapper), 'codex': '', 'kimi': ''}  # the missing one is not kept
    assert s['agent']['cli'] == 'claude' and s['features']['agent_jobs'] is True


def test_command_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    agents_found(monkeypatch, 'codex')
    main(['init', '-y', '--agent', 'codex', '--codex-command', 'npx @openai/codex'])
    s = Board().settings()
    assert s['agent']['cli'] == 'codex' and s['agent']['commands'] == {
        'claude': '',
        'codex': 'npx @openai/codex',
        'kimi': '',
    }


def test_not_a_terminal_means_no_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    agents_found(monkeypatch, 'claude', 'codex')
    monkeypatch.setattr('sys.stdin', io.StringIO())
    monkeypatch.setattr('builtins.input', lambda *_: pytest.fail('asked a question'))
    main(['init'])
    s = Board().settings()
    assert s['agent']['cli'] == 'claude' and 'ai_review' in ids(Board())
    assert s['features']['agent_jobs'] is True  # review and rework default to on, work to off
