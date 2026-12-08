"""Settings from environment variables and detection of the agent that runs the CLI."""

import os
from pathlib import Path

DEFAULT_PORT = 7777


def home() -> Path:
    """Where the database and artifact files live."""
    return Path(os.environ.get('TANDEM_HOME') or Path.home() / '.tandem').expanduser()


def port() -> int:
    return int(os.environ.get('TANDEM_PORT') or DEFAULT_PORT)


def base_url() -> str:
    return (os.environ.get('TANDEM_URL') or f'http://127.0.0.1:{port()}').rstrip('/')


def human_name() -> str:
    return os.environ.get('TANDEM_HUMAN') or 'human'


# Environment variables that coding agents set in the shell commands they run, checked in order.
AGENT_MARKERS = (
    ('CLAUDECODE', 'claude'),
    ('CODEX_SANDBOX', 'codex'),
    ('CODEX_SANDBOX_NETWORK_DISABLED', 'codex'),
    ('CODEX_THREAD_ID', 'codex'),
    ('GEMINI_CLI', 'gemini'),
    ('CURSOR_AGENT', 'cursor'),
    ('CURSOR_TRACE_ID', 'cursor'),
)


def agent_name() -> str:
    """Name written to the history for agent actions: TANDEM_AUTHOR, else detected from the environment."""
    if explicit := os.environ.get('TANDEM_AUTHOR'):
        return explicit
    for var, name in AGENT_MARKERS:
        if os.environ.get(var):
            return name
    if generic := os.environ.get('AI_AGENT'):  # e.g. "claude-code_2-1-336_agent"
        return generic.split('_', 1)[0] or 'agent'
    return 'agent'
