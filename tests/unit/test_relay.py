"""The relay against a real CUGA ACP adapter over a pipe (scripted runner, no model)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
from typing import Any

import pytest

pytest.importorskip("acp")
pytest.importorskip("cuga.backend.server.acp.agent")

from cuga_dam.relay import Relay, SessionMap  # noqa: E402

pytestmark = [pytest.mark.unit, pytest.mark.anyio]

FIXTURE = Path(__file__).parents[1] / "fixtures" / "fake_cuga.py"


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["CUGA_DAM_ACP"] = f"{sys.executable} {FIXTURE}"
    env["CUGA_FOLDER"] = str(tmp_path / ".cuga")
    env["CUGA_DAM_SHARED"] = "0"  # a CUGA per relay here; tests/unit/test_shared_server.py covers sharing
    src = str(Path(__file__).parents[2] / "src")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    return env


def _servers() -> list[Any]:
    from acp.schema import HttpMcpServer

    return [HttpMcpServer(type="http", name="platform-outbound", url="http://platform.local/mcp", headers=[])]


class _Events:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.changed = asyncio.Event()

    def __call__(self, event: dict[str, Any]) -> None:
        self.items.append(event)
        self.changed.set()

    async def wait_for(self, ev: str, timeout: float = 30) -> dict[str, Any]:
        async def find() -> dict[str, Any]:
            while True:
                for item in self.items:
                    if item["ev"] == ev:
                        return item
                self.changed.clear()
                await self.changed.wait()

        return await asyncio.wait_for(find(), timeout)

    def text(self, turn: str) -> str:
        return "".join(e["text"] for e in self.items if e["ev"] == "text" and e["turn"] == turn)


def _relay(tmp_path: Path, events: _Events, sessions: SessionMap | None = None) -> Relay:
    sessions = sessions or SessionMap(tmp_path / "relay-sessions.sqlite3")
    return Relay(events, sessions, env=_env(tmp_path), mcp_servers=_servers)


def _prompt(
    turn: str, text: str, session: str = "pi-1", model: str | None = "cb/test-model"
) -> dict[str, Any]:
    return {"op": "prompt", "turn": turn, "session": session, "text": text, "model": model}


async def test_prompt_streams_cugas_text_with_the_sessions_model_and_mcp_servers(tmp_path: Path) -> None:
    events = _Events()
    relay = _relay(tmp_path, events)
    await relay.handle(_prompt("t1", "hello"))
    await relay.wait()
    await relay.close()

    assert events.items[-1] == {"ev": "done", "turn": "t1", "stopReason": "end_turn"}
    text = events.text("t1")
    assert text.startswith("first:echo[model=cb/test-model session=pi-1 servers=['platform-outbound'] pid=")
    assert text.endswith("]: hello")


async def test_new_relay_loads_the_mapped_cuga_session_without_replaying_it(tmp_path: Path) -> None:
    sessions_path = tmp_path / "relay-sessions.sqlite3"
    first = _Events()
    relay = _relay(tmp_path, first, SessionMap(sessions_path))
    await relay.handle(_prompt("t1", "one"))
    await relay.wait()
    await relay.close()
    mapped = SessionMap(sessions_path).get("pi-1")
    assert mapped

    second = _Events()
    relay = _relay(tmp_path, second, SessionMap(sessions_path))
    await relay.handle(_prompt("t2", "two"))
    await relay.wait()
    await relay.close()

    assert SessionMap(sessions_path).get("pi-1") == mapped
    # Only this turn's text reaches Pi; session/load's replay of turn one does not.
    assert second.text("t2").endswith(": two")
    assert "one" not in second.text("t2")
    assert [e["turn"] for e in second.items if e["ev"] == "text"] == ["t2", "t2"]


async def test_another_model_or_session_restarts_cuga(tmp_path: Path) -> None:
    events = _Events()
    relay = _relay(tmp_path, events)
    await relay.handle(_prompt("t1", "a", model="cb/one"))
    await relay.wait()
    await relay.handle(_prompt("t2", "b", model="cb/two"))
    await relay.wait()
    await relay.handle(_prompt("t3", "c", model="cb/two", session="pi-2"))
    await relay.wait()
    await relay.close()

    assert "model=cb/one session=pi-1" in events.text("t1")
    assert "model=cb/two session=pi-1" in events.text("t2")
    assert "model=cb/two session=pi-2" in events.text("t3")


@pytest.mark.parametrize(("allow", "answer"), [(True, "approved=True"), (False, "approved=False")])
async def test_permission_round_trip(tmp_path: Path, allow: bool, answer: str) -> None:
    events = _Events()
    relay = _relay(tmp_path, events)
    await relay.handle(_prompt("t1", "ASK to run"))
    asked = await events.wait_for("permission")
    assert asked["turn"] == "t1"
    assert asked["title"] == "Review shell command\n\nCode to execute:\necho hi"
    assert asked["code"] == "echo hi"

    await relay.handle({"op": "permission", "turn": "t1", "permission": asked["permission"], "allow": allow})
    await relay.wait()
    await relay.close()
    assert events.items[-1]["ev"] == "done"
    assert answer in events.text("t1")


async def test_cancel_stops_the_turn(tmp_path: Path) -> None:
    events = _Events()
    relay = _relay(tmp_path, events)
    await relay.handle(_prompt("t1", "warm up"))
    await relay.wait()
    await relay.handle(_prompt("t2", "SLOW please"))
    await asyncio.sleep(1)
    await relay.handle({"op": "cancel", "turn": "t2"})
    await relay.wait()
    await relay.close()

    assert events.items[-1] == {"ev": "done", "turn": "t2", "stopReason": "cancelled"}


async def test_a_repeated_turn_is_refused_so_cuga_never_runs_it_twice(tmp_path: Path) -> None:
    events = _Events()
    relay = _relay(tmp_path, events)
    await relay.handle(_prompt("t1", "hello"))
    await relay.wait()
    await relay.handle(_prompt("t1", "hello"))
    await relay.close()

    assert events.items[-1] == {"ev": "error", "turn": "t1", "message": "cuga-relay: turn already sent"}
    assert [e["ev"] for e in events.items].count("done") == 1


async def test_a_failed_start_is_reported_as_a_final_error(tmp_path: Path) -> None:
    events = _Events()
    env = _env(tmp_path)
    env["CUGA_DAM_ACP"] = f"{sys.executable} -c raise(SystemExit(3))"
    relay = Relay(events, SessionMap(tmp_path / "s.sqlite3"), env=env, mcp_servers=_servers)
    await relay.handle(_prompt("t1", "hello"))
    await relay.wait()
    await relay.close()

    assert events.items[-1]["ev"] == "error"
    assert events.items[-1]["message"].startswith("cuga-relay: CUGA turn failed")


def test_session_map_round_trip(tmp_path: Path) -> None:
    sessions = SessionMap(tmp_path / "map.sqlite3")
    sessions.put("pi-1", "cuga-1")
    sessions.put("pi-1", "cuga-2")
    assert sessions.get("pi-1") == "cuga-2"
    assert sessions.get("pi-2") is None
    assert [row["cugaSession"] for row in sessions.all()] == ["cuga-2"]
