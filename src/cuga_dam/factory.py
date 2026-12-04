"""Construct the DAM-configured ACP agent without changing CUGA's default."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def store_path(env: dict[str, str] | None = None) -> str:
    """Where the ACP session store lives: in CUGA_FOLDER, or in memory without one."""
    env = os.environ if env is None else env
    folder = env.get("CUGA_FOLDER")
    return str(Path(folder) / "acp-sessions.sqlite3") if folder else ":memory:"


def create_agent(runner: Any | None = None) -> Any:
    from cuga.backend.server.acp.agent import CugaAcpAgent

    from .runner import create_runner
    from .session_store import AcpSessionStore

    active_runner = runner if runner is not None else create_runner()
    return CugaAcpAgent(active_runner, session_store=AcpSessionStore(store_path()))
