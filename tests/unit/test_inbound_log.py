"""The ACP input trace records calls without leaking managed MCP credentials."""

from __future__ import annotations

import json
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from cuga_dam.inbound_log import AcpInboundLog, open_inbound_log


pytestmark = pytest.mark.unit


@pytest.mark.unit
def test_inbound_log_records_requests_notifications_and_responses_with_redaction(tmp_path: Path) -> None:
    path = tmp_path / "acp-inbound.jsonl"
    trace = AcpInboundLog(path)

    def event(direction: str, message: dict) -> SimpleNamespace:
        return SimpleNamespace(direction=SimpleNamespace(value=direction), message=message)

    trace(event("outgoing", {"jsonrpc": "2.0", "method": "session/update", "id": 1}))
    trace(
        event(
            "incoming",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {
                    "cwd": "/app/working-dir",
                    "mcpServers": [
                        {
                            "type": "http",
                            "url": "https://user:pass@mcp.example/path?access_token=private",
                            "headers": [{"name": "Authorization", "value": "Bearer private"}],
                        }
                    ],
                },
            },
        )
    )
    trace(event("incoming", {"jsonrpc": "2.0", "method": "session/cancel", "params": {}}))
    trace(event("incoming", {"jsonrpc": "2.0", "id": 3, "result": {"token": "private"}}))
    trace.close()

    lines = path.read_text().splitlines()
    entries = [json.loads(line) for line in lines]
    assert [entry["kind"] for entry in entries] == ["request", "notification", "response"]
    assert [entry["method"] for entry in entries] == ["session/new", "session/cancel", None]
    assert entries[0]["message"]["params"]["mcpServers"][0]["url"] == "https://mcp.example/..."
    assert entries[0]["message"]["params"]["mcpServers"][0]["headers"] == "[REDACTED]"
    assert entries[2]["message"]["result"]["token"] == "[REDACTED]"
    assert "private" not in "\n".join(lines)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.unit
def test_inbound_log_uses_cuga_folder_and_appends(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "cuga"
    monkeypatch.setenv("CUGA_FOLDER", str(folder))
    monkeypatch.delenv("CUGA_ACP_INBOUND_LOG", raising=False)
    for request_id in (1, 2):
        trace = open_inbound_log()
        assert trace is not None
        trace(
            SimpleNamespace(
                direction=SimpleNamespace(value="incoming"),
                message={"jsonrpc": "2.0", "id": request_id, "method": "initialize", "params": {}},
            )
        )
        trace.close()
    entries = [json.loads(line) for line in (folder / "acp-inbound.jsonl").read_text().splitlines()]
    assert [entry["id"] for entry in entries] == [1, 2]
