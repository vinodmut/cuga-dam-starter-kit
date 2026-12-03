"""DAM owns its inbound trace and closes it after the ACP runtime exits."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cuga_dam import entrypoint
from cuga_dam.inbound_log import AcpInboundLog

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("runtime_error", [False, True])
def test_entrypoint_records_inbound_messages_and_closes_trace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtime_error: bool
) -> None:
    trace = AcpInboundLog(tmp_path / "acp-inbound.jsonl")
    monkeypatch.setattr(entrypoint, "open_inbound_log", lambda: trace)

    def runtime(**kwargs: Any) -> int:
        assert kwargs["agent_factory"] is entrypoint.create_agent
        assert kwargs["observers"] == [trace]
        trace(
            SimpleNamespace(
                direction=SimpleNamespace(value="incoming"),
                message={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
        )
        if runtime_error:
            raise RuntimeError("runtime failed")
        return 7

    monkeypatch.setattr(entrypoint, "stdio_main", runtime)
    if runtime_error:
        with pytest.raises(RuntimeError, match="runtime failed"):
            entrypoint.main()
    else:
        assert entrypoint.main() == 7
    assert trace._file.closed
    assert json.loads((tmp_path / "acp-inbound.jsonl").read_text())["method"] == "initialize"
