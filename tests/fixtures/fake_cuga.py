"""A CUGA ACP server for relay tests: the kit's real factory and session store
around CUGA's real ACP adapter, with a scripted runner in place of the model.

Prompts starting with ASK pause on an approval; SLOW waits until cancelled.
"""

from __future__ import annotations

import asyncio
import os

from cuga.backend.server.acp.stdio import main
from cuga.backend.server.agent_protocol.events import AgentStreamEvent

from cuga_dam.factory import create_agent


class ScriptedRunner:
    mcp_transports = ("http", "sse")

    def __init__(self) -> None:
        self.servers: dict[str, list] = {}

    def configure_session(self, context_id: str, mcp_servers: list) -> None:
        self.servers[context_id] = list(mcp_servers)

    async def run(self, message: str, context_id: str | None = None, approval: dict | None = None):
        if approval is not None:
            yield AgentStreamEvent(
                "final_answer", {"text": f"approved={approval.get('confirmed')}"}, final=True
            )
            return
        if message.startswith("ASK"):
            yield AgentStreamEvent(
                "input_required",
                {"text": "Review shell command", "action_id": "action-1", "approval_code": "echo hi"},
                final=True,
            )
            return
        if message.startswith("SLOW"):
            await asyncio.sleep(60)
        servers = [server.name for server in self.servers.get(context_id or "", [])]
        model = os.environ.get("CUGA_DAM_MODEL", "")
        session = os.environ.get("CUGA_DAM_SESSION_ID", "")
        yield AgentStreamEvent("agent_message", {"text": "first:"})
        yield AgentStreamEvent(
            "final_answer",
            {"text": f"echo[model={model} session={session} servers={servers} pid={os.getpid()}]: {message}"},
            final=True,
        )

    async def shutdown(self) -> None:
        return None


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["--listen"] and os.environ.get("FAKE_CUGA_NO_LISTEN") == "1":
        raise SystemExit(3)
    if sys.argv[1:2] == ["--listen"]:
        from pathlib import Path

        from cuga_dam.server import serve

        raise SystemExit(asyncio.run(serve(Path(sys.argv[2]), runner=ScriptedRunner())))
    raise SystemExit(main(runner=ScriptedRunner(), agent_factory=create_agent))
