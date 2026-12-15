"""Run separately with Chrome installed: uv run --with playwright pytest tests/browser.py."""

import socket
from collections.abc import Iterator
from threading import Thread

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

from tandemboard.db import Board


@pytest.fixture
def url(board: Board, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    from tandemboard import server

    monkeypatch.setattr(server, 'board', board)
    monkeypatch.setenv('TANDEM_RUNNER', '0')
    board.update_settings({'onboarded': True})
    with socket.create_server(('127.0.0.1', 0)) as sock:
        app = uvicorn.Server(uvicorn.Config(server.app, log_level='warning'))
        thread = Thread(target=app.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{sock.getsockname()[1]}'
        finally:
            app.should_exit = True
            thread.join(timeout=5)


@pytest.mark.parametrize(('locale', 'theme'), [('ru', 'light'), ('en', 'dark')])
def test_board_and_sessions(board: Board, url: str, locale: str, theme: str) -> None:
    task = board.create_task('Search', 'human', 'me', project='one', assignee='agent', cli='codex')
    board.update_project_settings('one', {'cli': 'claude'})
    board.create_task('Another', 'human', 'me', project='two')
    run = board.create_run('work', task_id=task['id'], project='one', cli='codex')
    board.update_run(run['id'], status='running')
    past = board.create_run('review', task_id=task['id'], project='one', cli='claude')
    board.update_run(past['id'], status='done')
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome')
        page = browser.new_page(viewport={'width': 1440, 'height': 900}, locale=locale, color_scheme=theme)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(f'{url}/?project=one')
        expect(page.locator('#agents-n')).to_have_text('1')
        expect(page.locator('html')).to_have_attribute('data-theme', theme)
        expect(page.locator('.card .activity')).to_contain_text('Codex')
        page.click('[data-person="claude"]')
        expect(page.locator('.card')).to_have_count(0)
        page.click('[data-person="codex"]')
        page.click('#board-modes [data-mode=list]')
        expect(page.locator('#board.list .card-title')).to_have_text('Search')
        page.click('[data-person="codex"]')
        page.click('#board-modes [data-mode=kanban]')
        page.click('header [data-add=backlog]')
        expect(page.locator('#new-status')).to_have_value('backlog')
        page.fill('#new-form [name=title]', 'Created here')
        page.click('#new-form .primary')
        expect(page.locator('#d-title')).to_have_value('Created here')
        page.click('#d-close')
        page.drag_and_drop('[data-status=backlog] .card', '[data-status=todo] header')
        expect(page.locator('[data-status=todo] .card')).to_have_count(2)
        page.reload()
        expect(page.locator('[data-status=todo] .card')).to_have_count(2)
        page.set_viewport_size({'width': 375, 'height': 812})
        expect(page.locator('#sidebar')).to_be_hidden()
        page.select_option('#person-filter', 'claude')
        expect(page.locator('.card-title')).to_have_text('Created here')
        page.select_option('#person-filter', '')
        expect(page.locator('.card')).to_have_count(2)
        page.click('#open-nav')
        page.click('#tab-agents')
        expect(page.locator('#sidebar')).to_be_hidden()
        expect(page.locator('#agents-view .agent-name')).to_have_text('Codex')
        expect(page.locator('[data-agents-tab=active]')).to_contain_text('Работают' if locale == 'ru' else 'Running')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.click('[data-agents-tab=history]')
        expect(page.locator('.session .agent-name')).to_have_text('Claude Code')
        page.click('.session-task')
        expect(page.locator('#d-title')).to_have_value('Search')
        page.click('#d-close')
        expect(page.locator('[data-agents-tab=history]')).to_have_attribute('aria-pressed', 'true')
        page.click('#open-nav')
        page.click('[data-scope="p:two"]')
        expect(page.locator('#agents-n')).to_have_text('0')
        expect(page.locator('.session')).to_have_count(0)
        assert not errors
        browser.close()
