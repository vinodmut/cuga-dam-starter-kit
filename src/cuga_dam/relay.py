"""Relay between the Pi extension and CUGA's ACP server.

DAM runs Pi as the harness. The kit's Pi extension (``pi/extensions/cuga-relay``)
registers CUGA as a model and starts ``cuga-dam-relay serve`` once per Pi
process. Each Pi turn becomes one ACP ``session/prompt`` to a CUGA ACP server
(``cuga-dam-acp``) that this relay keeps running as its child.

The relay and the extension speak JSON Lines on stdin and stdout.

In (from the extension)::

    {"op": "prompt", "turn": "t1", "session": "<pi session id>", "text": "...", "model": "cb/..."}
    {"op": "permission", "turn": "t1", "permission": "p1", "allow": true}
    {"op": "cancel", "turn": "t1"}

Out (to the extension)::

    {"ev": "ready"}
    {"ev": "text", "turn": "t1", "text": "..."}
    {"ev": "permission", "turn": "t1", "permission": "p1", "title": "...", "code": "..."}
    {"ev": "done", "turn": "t1", "stopReason": "end_turn"}
    {"ev": "error", "turn": "t1", "message": "..."}

The Pi session id maps to a CUGA ACP session id in
``$CUGA_FOLDER/relay-sessions.sqlite3``, so a new Pi process (after a restart,
or for the next Slack turn) loads the same CUGA conversation.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import Any, Callable

WORK_DIR = "/home/agent/work"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def cuga_folder(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("CUGA_FOLDER") or Path.home() / "work" / ".cuga")


def install_root(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("CUGA_DAM_ROOT") or Path.home() / ".local" / "share" / "cuga-dam")


def acp_command(env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    configured = env.get("CUGA_DAM_ACP")
    if configured:
        return configured.split()
    return [str(install_root(env) / "bin" / "cuga-dam-acp")]


class SessionMap:
    """Pi session id -> CUGA ACP session id, kept across Pi processes."""

    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS sessions ("
            " pi_session TEXT PRIMARY KEY, cuga_session TEXT NOT NULL,"
            " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self._db.commit()

    def get(self, pi_session: str) -> str | None:
        row = self._db.execute(
            "SELECT cuga_session FROM sessions WHERE pi_session = ?", (pi_session,)
        ).fetchone()
        return row[0] if row else None

    def put(self, pi_session: str, cuga_session: str) -> None:
        now = _now()
        self._db.execute(
            "INSERT INTO sessions (pi_session, cuga_session, created_at, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(pi_session) DO UPDATE SET cuga_session = excluded.cuga_session,"
            " updated_at = excluded.updated_at",
            (pi_session, cuga_session, now, now),
        )
        self._db.commit()

    def touch(self, pi_session: str) -> None:
        self._db.execute("UPDATE sessions SET updated_at = ? WHERE pi_session = ?", (_now(), pi_session))
        self._db.commit()

    def all(self) -> list[dict[str, str]]:
        rows = self._db.execute(
            "SELECT pi_session, cuga_session, created_at, updated_at FROM sessions ORDER BY updated_at"
        )
        return [{"piSession": r[0], "cugaSession": r[1], "createdAt": r[2], "updatedAt": r[3]} for r in rows]

    def close(self) -> None:
        self._db.close()


@dataclass
class _Turn:
    turn: str
    pi_session: str
    permissions: dict[str, asyncio.Future[bool | None]] = field(default_factory=dict)


class RelayClient:
    """The ACP client side the CUGA server talks to."""

    def __init__(self, emit: Callable[[dict[str, Any]], None]) -> None:
        self._emit = emit
        self.turn: _Turn | None = None
        self.replaying = False
        self._ids = itertools.count(1)

    async def session_update(self, session_id: str, update: Any, **_kwargs: Any) -> None:
        del session_id
        if self.replaying or self.turn is None:
            return
        if getattr(update, "session_update", "") != "agent_message_chunk":
            return
        text = getattr(getattr(update, "content", None), "text", None)
        if isinstance(text, str) and text:
            self._emit({"ev": "text", "turn": self.turn.turn, "text": text})

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **_kwargs: Any
    ) -> Any:
        from acp.schema import AllowedOutcome, DeniedOutcome, RequestPermissionResponse

        del session_id
        turn = self.turn
        if turn is None:
            return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))
        permission = f"p{next(self._ids)}"
        future: asyncio.Future[bool | None] = asyncio.get_running_loop().create_future()
        turn.permissions[permission] = future
        raw = getattr(tool_call, "raw_input", None)
        code = raw.get("code") if isinstance(raw, dict) else None
        self._emit(
            {
                "ev": "permission",
                "turn": turn.turn,
                "permission": permission,
                "title": getattr(tool_call, "title", None) or "CUGA requests permission to continue.",
                "code": code if isinstance(code, str) else None,
            }
        )
        try:
            allow = await future
        finally:
            turn.permissions.pop(permission, None)
        wanted = "allow_once" if allow else "reject_once"
        option = next((item for item in options if item.kind == wanted), None)
        if allow is None or option is None:
            return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))
        return RequestPermissionResponse(
            outcome=AllowedOutcome(outcome="selected", optionId=option.option_id)
        )


class CugaChild:
    """One running CUGA ACP server, started for one model and Pi session."""

    def __init__(self, client: RelayClient, model: str | None, pi_session: str) -> None:
        self.client = client
        self.model = model
        self.pi_session = pi_session
        self.cuga_session: str | None = None
        self.connection: Any = None
        self._stack = AsyncExitStack()

    async def start(self, env: dict[str, str]) -> None:
        from acp import spawn_agent_process

        child_env = dict(env)
        child_env["CUGA_DAM_SESSION_ID"] = self.pi_session
        if self.model:
            child_env["CUGA_DAM_MODEL"] = self.model
        command = acp_command(env)
        folder = cuga_folder(env)
        folder.mkdir(parents=True, exist_ok=True)
        log = open(folder / "cuga-acp.log", "ab")  # noqa: SIM115 - closed with the stack
        self._stack.callback(log.close)
        self.connection, _process = await self._stack.enter_async_context(
            spawn_agent_process(
                self.client,
                *command,
                env=child_env,
                cwd=WORK_DIR if Path(WORK_DIR).is_dir() else None,
                transport_kwargs={"shutdown_timeout": 5, "stderr": log},
            )
        )
        await self._initialize()

    async def _initialize(self) -> None:
        from acp import PROTOCOL_VERSION
        from acp.schema import ClientCapabilities, Implementation

        initialized = await self.connection.initialize(
            protocol_version=PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(),
            client_info=Implementation(name="cuga-dam-relay", version="1"),
        )
        if not getattr(initialized.agent_capabilities, "load_session", False):
            raise RuntimeError("CUGA's ACP server does not support session/load; reinstall the kit")

    async def open_session(self, sessions: SessionMap, mcp_servers: list[Any]) -> str:
        from acp import RequestError

        cwd = WORK_DIR if Path(WORK_DIR).is_dir() else str(Path.cwd())
        mapped = sessions.get(self.pi_session)
        if mapped:
            self.client.replaying = True
            try:
                await self.connection.load_session(cwd=cwd, session_id=mapped, mcp_servers=mcp_servers)
                self.cuga_session = mapped
            except RequestError:
                self.cuga_session = None
            finally:
                self.client.replaying = False
        if self.cuga_session is None:
            created = await self.connection.new_session(cwd=cwd, mcp_servers=mcp_servers)
            self.cuga_session = created.session_id
            sessions.put(self.pi_session, self.cuga_session)
        return self.cuga_session

    async def close(self) -> None:
        await self._stack.aclose()


def owner_setting(name: str, path: Path | None = None) -> str | None:
    """A NAME=value line from the owner settings file, read as text (the file is never run)."""
    path = path or Path.home() / ".config" / "cuga-dam" / "env"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    value = None
    for line in lines:
        key, sep, rest = line.strip().removeprefix("export ").partition("=")
        if sep and key.strip() == name:
            value = rest.split("#", 1)[0].strip().strip("'\"")
    return value


def shared_enabled(env: dict[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    value = env.get("CUGA_DAM_SHARED") or owner_setting("CUGA_DAM_SHARED")
    return (value or "1") != "0"


def shared_socket(env: dict[str, str], model: str | None) -> Path:
    """The shared server's socket: one per model and settings, so a change starts a fresh one."""
    digest = hashlib.sha256((model or "").encode())
    for path in (Path.home() / ".config" / "cuga-dam" / "env", install_root(env) / "installed.json"):
        try:
            digest.update(b"\0" + path.read_bytes())
        except OSError:
            digest.update(b"\0-")
    return cuga_folder(env) / "run" / f"acp-{digest.hexdigest()[:16]}.sock"


class SharedCuga(CugaChild):
    """A connection to the agent's warm CUGA server, started detached if none is running.

    The server outlives this Pi process, so the next session's turn finds CUGA warm. It
    serves every session, so it is started without a session id: its model calls are not
    booked to one DAM session.
    """

    async def start(self, env: dict[str, str]) -> None:
        import acp

        path = shared_socket(env, self.model)
        reader, writer = await self._connect_or_launch(env, path)
        self._stack.callback(writer.close)
        self.connection = acp.connect_to_agent(self.client, writer, reader)
        self._stack.push_async_callback(self.connection.close)
        await self._initialize()

    @staticmethod
    async def _connect(path: Path) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        try:
            return await asyncio.open_unix_connection(str(path), limit=16 * 1024 * 1024)
        except (FileNotFoundError, ConnectionRefusedError):
            return None

    async def _connect_or_launch(
        self, env: dict[str, str], path: Path
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        streams = await self._connect(path)
        if streams is not None:
            return streams
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(path.with_suffix(".lock"), "w")  # noqa: SIM115 - closed below
        try:
            # One relay starts the server; the others wait on the lock, then connect.
            await asyncio.to_thread(fcntl.flock, lock, fcntl.LOCK_EX)
            streams = await self._connect(path)
            if streams is not None:
                return streams
            return await self._launch(env, path)
        finally:
            lock.close()

    async def _launch(
        self, env: dict[str, str], path: Path
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        server_env = dict(env)
        server_env["CUGA_DAM_SESSION_ID"] = ""
        if self.model:
            server_env["CUGA_DAM_MODEL"] = self.model
        log = open(cuga_folder(env) / "cuga-acp.log", "ab")  # noqa: SIM115 - the server keeps it
        process = subprocess.Popen(
            [*acp_command(env), "--listen", str(path)],
            env=server_env,
            cwd=WORK_DIR if Path(WORK_DIR).is_dir() else None,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        log.close()
        deadline = time.monotonic() + float(env.get("CUGA_DAM_SERVER_START_TIMEOUT") or 120)
        while time.monotonic() < deadline:
            streams = await self._connect(path)
            if streams is not None:
                return streams
            if process.poll() is not None:
                raise RuntimeError(f"CUGA's shared server exited with code {process.returncode}")
            await asyncio.sleep(0.2)
        raise RuntimeError("CUGA's shared server did not start in time")


class Relay:
    def __init__(
        self,
        emit: Callable[[dict[str, Any]], None],
        sessions: SessionMap,
        env: dict[str, str] | None = None,
        mcp_servers: Callable[[], list[Any]] | None = None,
    ) -> None:
        from .mcp_tools import pi_mcp_servers

        self._emit = emit
        self._sessions = sessions
        self._env = dict(os.environ if env is None else env)
        self._mcp_servers = mcp_servers or (lambda: pi_mcp_servers(env=self._env))
        self.client = RelayClient(emit)
        self._child: CugaChild | None = None
        self._running: asyncio.Task[None] | None = None
        self._seen_turns: set[str] = set()

    async def _ensure_child(self, model: str | None, pi_session: str) -> CugaChild:
        child = self._child
        if child is not None and (child.model != model or child.pi_session != pi_session):
            await child.close()
            child = self._child = None
        if child is None and shared_enabled(self._env):
            shared = SharedCuga(self.client, model, pi_session)
            try:
                await shared.start(self._env)
                child = shared
            except Exception as exc:  # fall back to a CUGA of this turn's own
                print(f"cuga-dam-relay: shared CUGA unavailable ({_describe(exc)})", file=sys.stderr)
                await shared.close()
        if child is None:
            child = CugaChild(self.client, model, pi_session)
            try:
                await child.start(self._env)
            except BaseException:
                await child.close()
                raise
        self._child = child
        return child

    async def _prompt(self, message: dict[str, Any]) -> None:
        from acp.schema import TextContentBlock

        turn = _Turn(str(message["turn"]), str(message["session"]))
        model = message.get("model") or None
        try:
            child = await self._ensure_child(model, turn.pi_session)
            cuga_session = child.cuga_session or await child.open_session(self._sessions, self._mcp_servers())
            self.client.turn = turn
            response = await child.connection.prompt(
                cuga_session, [TextContentBlock(type="text", text=str(message.get("text") or ""))]
            )
            self._sessions.touch(turn.pi_session)
            self._emit({"ev": "done", "turn": turn.turn, "stopReason": response.stop_reason})
        except asyncio.CancelledError:
            self._emit({"ev": "done", "turn": turn.turn, "stopReason": "cancelled"})
        except Exception as exc:  # reported to Pi as a failed turn
            self._emit({"ev": "error", "turn": turn.turn, "message": _describe(exc)})
            if self._child is not None:
                await self._child.close()
                self._child = None
        finally:
            for future in turn.permissions.values():
                if not future.done():
                    future.set_result(None)
            self.client.turn = None

    async def handle(self, message: dict[str, Any]) -> None:
        op = message.get("op")
        if op == "prompt":
            turn = str(message.get("turn"))
            if turn in self._seen_turns:
                # Pi may retry a turn; never run CUGA's side effects twice.
                self._emit({"ev": "error", "turn": turn, "message": "cuga-relay: turn already sent"})
                return
            self._seen_turns.add(turn)
            if self._running is not None and not self._running.done():
                self._emit({"ev": "error", "turn": turn, "message": "cuga-relay: another turn is running"})
                return
            self._running = asyncio.create_task(self._prompt(message))
        elif op == "permission":
            turn = self.client.turn
            future = turn.permissions.get(str(message.get("permission"))) if turn else None
            if future is not None and not future.done():
                allow = message.get("allow")
                future.set_result(bool(allow) if allow is not None else None)
        elif op == "cancel":
            turn = self.client.turn
            if turn is not None and turn.turn == str(message.get("turn")):
                for future in turn.permissions.values():
                    if not future.done():
                        future.set_result(None)
                child = self._child
                if child is not None and child.cuga_session:
                    await child.connection.cancel(session_id=child.cuga_session)

    async def wait(self) -> None:
        if self._running is not None:
            await asyncio.gather(self._running, return_exceptions=True)

    async def close(self) -> None:
        await self.wait()
        if self._child is not None:
            await self._child.close()
            self._child = None
        self._sessions.close()


def _describe(exc: BaseException) -> str:
    # Pi retries errors whose text looks transient; keep this one final.
    text = str(exc) or type(exc).__name__
    return f"cuga-relay: CUGA turn failed ({type(exc).__name__}: {text[:500]})"


async def _read_lines(stream: asyncio.StreamReader):
    while True:
        try:
            line = await stream.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            if exc.partial.strip():
                yield exc.partial
            return
        except asyncio.LimitOverrunError as exc:
            # Drop an oversized line rather than stop the relay.
            await stream.readexactly(exc.consumed)
            continue
        if line.strip():
            yield line


async def serve() -> int:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=16 * 1024 * 1024)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    out = sys.stdout.buffer

    def emit(event: dict[str, Any]) -> None:
        # ensure_ascii keeps U+2028/U+2029 escaped, so a line is always one JSON value.
        out.write(json.dumps(event, ensure_ascii=True).encode() + b"\n")
        out.flush()

    relay = Relay(emit, SessionMap(cuga_folder() / "relay-sessions.sqlite3"))
    emit({"ev": "ready"})
    try:
        async for line in _read_lines(reader):
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                await relay.handle(message)
    finally:
        await relay.close()
    return 0


async def check() -> int:
    """Start CUGA's ACP server and open a session, with no model call."""
    import tempfile

    events: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        sessions = SessionMap(Path(tmp) / "check.sqlite3")
        env = dict(os.environ, CUGA_DAM_ALLOW_NO_ROUTER="1", CUGA_DAM_SHARED="0")
        relay = Relay(events.append, sessions, env=env, mcp_servers=lambda: [])
        child = await relay._ensure_child(None, "cuga-dam-relay-check")
        try:
            session = await child.open_session(sessions, [])
        finally:
            await relay.close()
    print(f"cuga-dam-relay: CUGA ACP server ready (session {session[:8]}…)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cuga-dam-relay", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="relay JSON Lines on stdin/stdout to CUGA (run by the Pi extension)")
    commands.add_parser("check", help="start CUGA's ACP server and open a session, with no model call")
    listing = commands.add_parser("sessions", help="list the Pi session -> CUGA session map")
    listing.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return asyncio.run(serve())
    if args.command == "check":
        try:
            return asyncio.run(check())
        except Exception as exc:
            print(f"cuga-dam-relay: check failed: {_describe(exc)}", file=sys.stderr)
            return 1
    rows = SessionMap(cuga_folder() / "relay-sessions.sqlite3").all()
    if args.json:
        print(json.dumps(rows, indent=1))
    else:
        for row in rows:
            print(f"{row['piSession']}  {row['cugaSession']}  {row['updatedAt']}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
