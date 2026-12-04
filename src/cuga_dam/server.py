"""A warm CUGA ACP server that every session's relay connects to over a Unix socket.

Pi closes a session's process soon after each turn, and the relay with it, so a CUGA
started per relay pays CUGA's start-up (about 10 s) on every Slack or schedule turn. This
server keeps one CUGA for the agent instead: the first relay that needs it starts it, every
later relay connects to its socket, and it exits after a quiet spell (or when it has built
many per-session agents, to recycle them) or when its socket is removed. The relay names
the socket after the model and settings, so a change of either starts a fresh server.

Each connection gets its own ACP adapter over one shared runner, session store and
checkpointer. A connection that ends cancels only its own turns.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any

log = logging.getLogger("cuga_dam.server")


def idle_seconds(env: dict[str, str] | None = None) -> float:
    env = os.environ if env is None else env
    return float(env.get("CUGA_DAM_SERVER_IDLE") or 1800)


def max_agents(env: dict[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    return int(env.get("CUGA_DAM_SERVER_MAX_AGENTS") or 32)


class _Kept:
    """Forwards to a shared object, but leaves it open when one connection shuts down."""

    def __init__(self, target: Any, kept: str) -> None:
        self._target = target
        self._kept = kept

    def __getattr__(self, name: str) -> Any:
        if name == self._kept:
            target = getattr(self._target, name)
            if asyncio.iscoroutinefunction(target):

                async def keep(*_args: Any, **_kwargs: Any) -> None:
                    return None

                return keep
            return lambda *_args, **_kwargs: None
        return getattr(self._target, name)


class _Discard(io.TextIOBase):
    def write(self, text: str) -> int:
        return len(text)


def _session_agents(runner: Any) -> int:
    return len(getattr(runner, "_mcp_agents", {}) or {})


async def serve(socket_path: Path, runner: Any | None = None, env: dict[str, str] | None = None) -> int:
    from acp import run_agent
    from cuga.backend.server.acp.agent import CugaAcpAgent
    from cuga.backend.server.acp.stdio import configure_logging

    from .factory import store_path
    from .inbound_log import open_inbound_log
    from .runner import create_runner
    from .session_store import AcpSessionStore

    env = dict(os.environ if env is None else env)
    configure_logging()
    runner = runner if runner is not None else create_runner()
    store = AcpSessionStore(store_path(env))
    inbound_log = open_inbound_log()
    observers = {"observers": [inbound_log]} if inbound_log is not None else {}
    active = 0
    quiet_since = time.monotonic()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal active, quiet_since
        active += 1
        agent = CugaAcpAgent(_Kept(runner, "shutdown"), session_store=_Kept(store, "close"))
        try:
            with contextlib.redirect_stdout(_Discard()):
                await run_agent(
                    agent, input_stream=writer, output_stream=reader, use_unstable_protocol=False, **observers
                )
        except Exception as exc:  # one relay's broken connection must not stop the server
            log.warning("connection ended with %s", type(exc).__name__)
        finally:
            with contextlib.suppress(Exception):
                await agent.shutdown()  # cancels this connection's turns; the runner stays
            with contextlib.suppress(Exception):
                writer.close()
            active -= 1
            quiet_since = time.monotonic()

    socket_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        socket_path.unlink()
    server = await asyncio.start_unix_server(handle, path=str(socket_path), limit=16 * 1024 * 1024)
    os.chmod(socket_path, 0o600)
    identity = socket_path.stat().st_ino
    socket_path.with_suffix(".pid").write_text(str(os.getpid()))
    idle, cap = idle_seconds(env), max_agents(env)
    try:
        while True:
            await asyncio.sleep(1)
            try:
                if socket_path.stat().st_ino != identity:
                    break  # another server took the socket over
            except FileNotFoundError:
                break
            if active == 0 and (time.monotonic() - quiet_since > idle or _session_agents(runner) > cap):
                break
    finally:
        server.close()
        with contextlib.suppress(FileNotFoundError, OSError):
            if socket_path.stat().st_ino == identity:
                socket_path.unlink()
                socket_path.with_suffix(".pid").unlink(missing_ok=True)
        with contextlib.suppress(Exception):
            await runner.shutdown()
        with contextlib.suppress(Exception):
            store.close()
        if inbound_log is not None:
            inbound_log.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python -m cuga_dam.server <socket path>", file=sys.stderr)
        return 2
    try:
        return asyncio.run(serve(Path(argv[0])))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
