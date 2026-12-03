"""Protocol-clean ACP stdio entry point for DAM's CUGA image."""

from __future__ import annotations

from cuga.backend.server.acp.stdio import main as stdio_main

from .factory import create_agent
from .inbound_log import open_inbound_log


def main() -> int:
    inbound_log = open_inbound_log()
    try:
        options = {"observers": [inbound_log]} if inbound_log is not None else {}
        return stdio_main(agent_factory=create_agent, **options)
    finally:
        if inbound_log is not None:
            inbound_log.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
