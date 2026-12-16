"""What board sessions may do: the deny rules each adapter gets, the profile shown before a start, the decision."""

import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tandemboard import agents, permissions
from tandemboard.agents import Codex, Job
from tandemboard.cli import main
from tandemboard.db import Board
from tandemboard.i18n import RU
from tandemboard.workflow import TEMPLATES


def claude_argv(tmp_path: Path, kind: str, interactive: bool = False, **kw: object) -> tuple[list[str], list[str]]:
    write = kind in ('work', 'rework')
    job = Job(kind, 'p', 's', tmp_path, 'sid', 'n', write=write, **kw)  # type: ignore[arg-type]
    argv = agents.Claude().argv(job, interactive=interactive)
    start = argv.index('--allowedTools') + 1
    end = argv.index('--disallowedTools')
    denied = argv[end + 1 :]
    denied = denied[: next((i for i, a in enumerate(denied) if a.startswith('--')), len(denied))]
    return argv[start:end], denied


def is_denied(command: str, denied: list[str]) -> bool:
    """Whether a Bash rule matches the command text the way Claude Code does: `*` stands for anything."""
    for rule in denied:
        if rule.startswith('Bash(') and rule.endswith(')'):
            pattern = '.*'.join(re.escape(part) for part in rule[5:-1].split('*'))
            if re.fullmatch(pattern, command, re.DOTALL):
                return True
    return False


def added_dirs(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == '--add-dir']


@pytest.mark.parametrize('interactive', [False, True])
def test_claude_reviewer_cannot_push_merge_or_approve(tmp_path: Path, interactive: bool) -> None:
    for kind in ('review', 'custom', 'prioritize'):
        _, denied = claude_argv(tmp_path, kind, interactive, extra_tools=['Bash(git *)'])
        for rule in ('Bash(git push *)', 'Bash(git commit *)', 'Bash(gh pr merge *)', 'Bash(glab mr approve *)'):
            assert rule in denied, (kind, rule)
        for cmd in (
            'git commit',
            'gh pr review --approve',
            'gh pr review --approve 22',
            'gh pr review 22 --approve',
            'gh pr review -a',
            'gh pr review -a 22',
            'gh pr review 22 -a',
            'gh pr close',
            'gh pr ready',
            'glab mr approve',
            'glab mr approve 5',
            'glab mr close',
            'gh pr merge',
            'gh api -X PUT repos/o/r/pulls/22/merge',
            'gh api repos/o/r/pulls/22/merge -f merge_method=squash',
            'gh api graphql -f query=\'mutation{mergePullRequest(input:{pullRequestId:"x"}){clientMutationId}}\'',
            'gh api repos/o/r/pulls/22/reviews -f event=APPROVE',
        ):
            assert is_denied(cmd, denied), (kind, cmd)
        for cmd in (
            'gh api repos/o/r/pulls/22/comments -f body="this breaks the merge request"',
            'gh api graphql -f query=\'{repository(owner:"o",name:"r"){pullRequest(number:22){mergeable}}}\'',
            'gh pr review 22 --request-changes -b "see the merge request"',
            'gh pr review 22 --comment -b "non-blocking"',
            'gh pr view 22',
        ):
            assert not is_denied(cmd, denied), (kind, cmd)
    allowed, _ = claude_argv(tmp_path, 'review', interactive)
    assert 'Edit(./.tandem/**)' in allowed and 'Edit' not in allowed and 'Bash(git *)' not in allowed
    _, denied = claude_argv(tmp_path, 'custom', interactive)
    assert 'Edit' in denied and 'Write' in denied


@pytest.mark.parametrize('interactive', [False, True])
def test_claude_implementation_may_push_but_not_merge(tmp_path: Path, interactive: bool) -> None:
    for kind in ('work', 'rework'):
        allowed, denied = claude_argv(tmp_path, kind, interactive)
        assert 'Bash(git *)' in allowed and 'Bash(git push *)' not in denied
        assert 'Bash(gh pr merge *)' in denied and 'Bash(glab mr merge)' in denied


@pytest.mark.parametrize('interactive', [False, True])
def test_codex_reviewer_cannot_write_the_repository(tmp_path: Path, interactive: bool) -> None:
    home = tmp_path / 'home'
    repo = tmp_path / 'repo'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
    review = Codex().argv(Job('review', 'p', 's', repo, 'run-1', 'n', write=False, home=home), interactive)
    work = Codex().argv(Job('work', 'p', 's', repo, 'run-1', 'n', write=True, home=home), interactive)
    assert added_dirs(review) == [str(home)]  # the board only: commits to the repository fail
    assert any(d.endswith('.git') for d in added_dirs(work))
    assert review[review.index('-s') + 1] == 'workspace-write'


def test_profiles_say_what_each_job_may_do() -> None:
    review = permissions.profile('claude', 'review', environ={})
    assert permissions.DENY_PUSH in review['denied'] and permissions.DENY_MERGE in review['denied']
    assert review['change'][0] == permissions.CHANGE_RULES and review['gaps'] == []
    assert permissions.WARN_PATTERNS in review['warnings']
    token = permissions.profile('claude', 'review', environ={'TANDEM_REVIEW_GH_TOKEN': 't'})
    assert permissions.SEND_COMMENTS_TOKEN in token['send'] and permissions.WARN_TOKEN_GITHUB in token['warnings']
    assert permissions.WARN_PATTERNS not in token['warnings']
    work = permissions.profile('claude', 'work', sessions='terminal', permission_mode='dontAsk', environ={})
    assert work['where'][0] == permissions.WHERE_TERMINAL and permissions.RUN_ASK in work['run']
    assert permissions.DENY_PUSH not in work['denied'] and permissions.SEND_PUSH in work['send']
    bypass = permissions.profile('claude', 'work', permission_mode='bypassPermissions', environ={})
    assert permissions.WARN_BYPASS in bypass['warnings']

    codex = permissions.profile('codex', 'review', environ={}, accepted=['codex_forge'])
    assert codex['where'][1] == permissions.WHERE_COPY and codex['denied'] == []
    assert codex['gaps'] == [{'id': 'codex_forge', 'text': permissions.GAPS['codex_forge'], 'accepted': True}]
    assert permissions.profile('codex', 'review', environ={'TANDEM_REVIEW_GITLAB_TOKEN': 't'})['gaps'] == []
    assert permissions.profile('codex', 'custom', 'write', environ={})['gaps'] == []
    assert permissions.gaps('codex', 'custom', 'read', {}) == ['codex_forge']
    assert permissions.blocking(['codex_forge'], ['codex_forge']) == []


def test_every_permission_message_has_russian_translation() -> None:
    texts = [v for k, v in vars(permissions).items() if k.isupper() and isinstance(v, str) and ' ' in v]
    texts += list(permissions.GAPS.values()) + list(permissions.JOB_TITLES.values())
    texts += [label for _, label in permissions.SECTIONS]
    assert sorted(t for t in texts if t not in RU) == []


def test_board_jobs_follow_the_columns() -> None:
    cols = [*TEMPLATES['ai_review'], {'id': 'x', 'job': 'custom', 'access': 'write'}, {'id': 'y', 'job': 'custom'}]
    assert permissions.board_jobs(cols, prioritize=True) == [
        ('review', ''),
        ('rework', ''),
        ('custom', 'write'),
        ('custom', 'read'),
        ('prioritize', ''),
    ]


def test_permissions_api_uses_unsaved_settings(board: Board) -> None:
    from tandemboard import server

    server.board = board
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    board.update_settings({'columns': TEMPLATES['ai_review']})
    data = client.post('/api/permissions', json={}).json()
    assert [j['kind'] for j in data['jobs']] == ['review', 'rework', 'prioritize'] and data['tokens'] == []
    assert all(j['cli'] == 'claude' for j in data['jobs'])
    data = client.post('/api/permissions', json={'agent': {'cli': 'codex'}, 'features': {'prioritize': False}}).json()
    assert [j['kind'] for j in data['jobs']] == ['review', 'rework']
    assert data['jobs'][0]['gaps'][0]['id'] == 'codex_forge' and not data['jobs'][0]['gaps'][0]['accepted']
    board.update_project_settings('shop', {'cli': 'codex'})
    data = client.post('/api/permissions', json={'project': 'shop'}).json()
    assert data['jobs'][0]['cli'] == 'codex'


def test_permissions_command(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review'], 'agent': {'cli': 'codex'}})
    main(['permissions', '-p', 'all'])
    out = capsys.readouterr().out
    assert 'AI review · Codex' in out and 'Codex cannot limit' in out and 'waits for your decision' in out
    assert 'agent.accepted_gaps' in out


def test_preview_lists_the_agent_a_task_picked(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    """A Codex task in a Claude project: its review gap must be shown so the human can allow it."""
    from tandemboard import server

    server.board = board
    client = TestClient(server.app, headers={'X-Tandem': '1'})
    board.update_settings({'columns': TEMPLATES['ai_review']})
    board.create_task('t', 'human', 'human', project='shop', cli='codex')
    data = client.post('/api/permissions', json={'project': 'shop'}).json()
    assert [(j['cli'], j['kind']) for j in data['jobs']] == [
        ('claude', 'review'),
        ('claude', 'rework'),
        ('claude', 'prioritize'),
        ('codex', 'review'),
        ('codex', 'rework'),
    ]
    assert data['jobs'][3]['gaps'][0]['id'] == 'codex_forge' and not data['jobs'][3]['gaps'][0]['accepted']
    assert all(not j['gaps'] for j in data['jobs'][:3])
    other = client.post('/api/permissions', json={'project': 'blog'}).json()
    assert all(j['cli'] == 'claude' for j in other['jobs'])
    main(['permissions', '-p', 'shop'])
    out = capsys.readouterr().out
    assert 'AI review · Codex' in out and 'waits for your decision' in out and 'agent.accepted_gaps' in out


def test_a_column_agent_shows_its_own_limits(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    """Claude on the board, Kimi Code as the reviewer: the review job is listed for Kimi and waits for a decision."""
    cols = [{**c, 'agent': 'kimi'} if c['id'] == 'ai_review' else dict(c) for c in TEMPLATES['ai_review']]
    board.update_settings({'columns': cols})
    jobs = permissions.project_profiles(board.settings(), None, board.columns(), environ={})
    assert [(j['cli'], j['kind']) for j in jobs] == [('kimi', 'review'), ('claude', 'rework'), ('claude', 'prioritize')]
    assert jobs[0]['gaps'][0]['id'] == permissions.KIMI_UNLIMITED
    assert permissions.RUN_KIMI in jobs[0]['run'] and permissions.WARN_KIMI in jobs[0]['warnings']
    # a reviewer token limits gh/glab only: Kimi can still commit and push, so the gap stays
    assert permissions.gaps('kimi', 'review', environ={'TANDEM_REVIEW_GH_TOKEN': 't'}) == [permissions.KIMI_UNLIMITED]
    assert permissions.gaps('kimi', 'work') == []
    main(['permissions', '-p', 'all'])
    assert 'AI review · Kimi Code' in capsys.readouterr().out


def test_workflow_agent_command(board: Board, capsys: pytest.CaptureFixture[str]) -> None:
    board.update_settings({'columns': TEMPLATES['ai_review']})
    main(['workflow', 'agent', 'ai_review', 'codex', '-p', 'all'])
    assert next(c for c in board.columns() if c['id'] == 'ai_review')['agent'] == 'codex'
    assert 'agent: review (codex)' in capsys.readouterr().out
    main(['workflow', 'agent', 'ai_review', 'none', '-p', 'all'])
    assert next(c for c in board.columns() if c['id'] == 'ai_review')['agent'] == ''
    with pytest.raises(SystemExit, match='starts no agent job'):
        main(['workflow', 'agent', 'todo', 'codex', '-p', 'all'])
