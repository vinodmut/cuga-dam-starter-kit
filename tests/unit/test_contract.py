"""Real ACP pipe contract for the kit's CUGA entrypoint: list and load survive a restart."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any

import pytest

pytest.importorskip("acp")
pytest.importorskip("cuga.backend.server.acp.agent")

from acp import PROTOCOL_VERSION, spawn_agent_process  # noqa: E402
from acp.schema import ClientCapabilities, Implementation, TextContentBlock  # noqa: E402

pytestmark = [pytest.mark.unit, pytest.mark.anyio]

FIXTURE = Path(__file__).parents[1] / "fixtures" / "fake_cuga.py"


class _Client:
    def __init__(self) -> None:
        self.updates: list[Any] = []

    async def session_update(self, session_id: str, update: Any, **_kwargs: Any) -> None:
        del session_id
        self.updates.append(update)

    async def request_permission(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no permission expected")


def _spawn(tmp_path: Path, client: _Client):
    env = dict(os.environ)
    env["CUGA_FOLDER"] = str(tmp_path / ".cuga")
    src = str(Path(__file__).parents[2] / "src")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    return spawn_agent_process(client, sys.executable, str(FIXTURE), env=env, cwd=str(tmp_path))


async def _initialize(connection: Any) -> Any:
    return await connection.initialize(
        protocol_version=PROTOCOL_VERSION,
        client_capabilities=ClientCapabilities(),
        client_info=Implementation(name="contract-client", version="1"),
    )


async def test_real_pipe_lists_and_loads_session_after_process_restart(tmp_path: Path) -> None:
    async with _spawn(tmp_path, _Client()) as (connection, _process):
        capabilities = (await _initialize(connection)).agent_capabilities
        assert capabilities.load_session is True
        assert capabilities.mcp_capabilities.http is True
        assert capabilities.mcp_capabilities.sse is True
        session_id = (await connection.new_session(cwd=str(tmp_path), mcp_servers=[])).session_id
        await connection.prompt(session_id, [TextContentBlock(type="text", text="hello")])

    client = _Client()
    async with _spawn(tmp_path, client) as (connection, _process):
        await _initialize(connection)
        listed = await connection.list_sessions(cwd=".")
        assert session_id in [item.session_id for item in listed.sessions]
        await connection.load_session(cwd=str(tmp_path), session_id=session_id, mcp_servers=[])
        assert [update.session_update for update in client.updates] == [
            "user_message_chunk",
            "agent_message_chunk",
            "agent_message_chunk",
        ]
        assert client.updates[0].content.text == "hello"
