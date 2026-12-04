"""The relay's shared, warm CUGA server: one per model and settings, outliving each relay."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import tempfile
from typing import Any

import pytest

pytest.importorskip("acp")
pytest.importorskip("cuga.backend.server.acp.agent")

from cuga_dam.relay import Relay, SessionMap, owner_setting, shared_socket  # noqa: E402

pytestmark = [pytest.mark.unit, pytest.mark.anyio]

FIXTURE = Path(__file__).parents[1] / "fixtures" / "fake_cuga.py"
PID = re.compile(r"pid=(\d+)")


@pytest.fixture
def folder():
    # A short path: macOS limits a Unix socket path to 104 bytes.
    path = Path(tempfile.mkdtemp(prefix="cdr", dir="/tmp"))
    yield path
    run = path / ".cuga" / "run"
    for pid_file in run.glob("*.pid") if run.is_dir() else []:
        try:
            os.kill(int(pid_file.read_text()), signal.SIGTERM)
        except (ValueError, ProcessLookupError):
            pass
    shutil.rmtree(path, ignore_errors=True)


def _env(folder: Path, **extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env["CUGA_DAM_ACP"] = f"{sys.executable} {FIXTURE}"
    env["CUGA_FOLDER"] = str(folder / ".cuga")
    env["CUGA_DAM_ROOT"] = str(folder / "root")
    env.pop("CUGA_DAM_SHARED", None)
    src = str(Path(__file__).parents[2] / "src")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    env.update(extra)
    return env


class _Events:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.changed = asyncio.Event()

    def __call__(self, event: dict[str, Any]) -> None:
        self.items.append(event)
        self.changed.set()

    async def wait_for(self, ev: str, timeout: float = 60) -> dict[str, Any]:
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


async def _turn(
    env: dict[str, str],
    folder: Path,
    text: str,
    *,
    turn: str,
    session: str = "pi-1",
    model: str = "cb/test-model",
) -> tuple[_Events, str]:
    events = _Events()
    relay = Relay(events, SessionMap(folder / "relay-sessions.sqlite3"), env=env, mcp_servers=lambda: [])
    await relay.handle({"op": "prompt", "turn": turn, "session": session, "text": text, "model": model})
    await relay.wait()
    await relay.close()
    assert events.items[-1]["ev"] == "done", events.items
    return events, events.text(turn)


def _pid(text: str) -> int:
    match = PID.search(text)
    assert match, text
    return int(match.group(1))


async def test_later_relays_reach_the_same_warm_server(folder: Path) -> None:
    env = _env(folder)
    _, first = await _turn(env, folder, "one", turn="t1")
    _, second = await _turn(env, folder, "two", turn="t2", session="pi-2")
    assert _pid(first) == _pid(second)
    assert _pid(first) != os.getpid()
    # A shared server serves every session, so it books no model call to one of them.
    assert "session= " in first and "model=cb/test-model" in first
    assert shared_socket(env, "cb/test-model").exists()


async def test_another_model_gets_its_own_server(folder: Path) -> None:
    env = _env(folder)
    _, first = await _turn(env, folder, "one", turn="t1", model="cb/one")
    _, second = await _turn(env, folder, "two", turn="t2", model="cb/two")
    assert _pid(first) != _pid(second)
    assert shared_socket(env, "cb/one") != shared_socket(env, "cb/two")


async def test_the_shared_server_loads_a_mapped_session_without_replaying_it(folder: Path) -> None:
    env = _env(folder)
    await _turn(env, folder, "remember this", turn="t1")
    mapped = SessionMap(folder / "relay-sessions.sqlite3").get("pi-1")
    events, text = await _turn(env, folder, "next", turn="t2")
    assert SessionMap(folder / "relay-sessions.sqlite3").get("pi-1") == mapped
    assert text.endswith(": next") and "remember this" not in text


async def test_approvals_work_through_the_shared_server(folder: Path) -> None:
    env = _env(folder)
    events = _Events()
    relay = Relay(events, SessionMap(folder / "relay-sessions.sqlite3"), env=env, mcp_servers=lambda: [])
    await relay.handle(
        {"op": "prompt", "turn": "t1", "session": "pi-1", "text": "ASK to run", "model": "cb/m"}
    )
    asked = await events.wait_for("permission")
    assert asked["code"] == "echo hi"
    await relay.handle({"op": "permission", "turn": "t1", "permission": asked["permission"], "allow": True})
    await relay.wait()
    await relay.close()
    assert "approved=True" in events.text("t1")


async def test_an_idle_server_exits_and_removes_its_socket(folder: Path) -> None:
    env = _env(folder, CUGA_DAM_SERVER_IDLE="1")
    await _turn(env, folder, "one", turn="t1")
    socket = shared_socket(env, "cb/test-model")
    for _ in range(50):
        if not socket.exists():
            break
        await asyncio.sleep(0.2)
    assert not socket.exists() and not socket.with_suffix(".pid").exists()


async def test_removing_the_socket_stops_the_server(folder: Path) -> None:
    env = _env(folder)
    _, text = await _turn(env, folder, "one", turn="t1")
    pid = _pid(text)
    shared_socket(env, "cb/test-model").unlink()
    # The server is this test process's child (the relay ran in-process), so reap it.
    for _ in range(50):
        done, _status = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            break
        await asyncio.sleep(0.2)
    else:
        pytest.fail("the server kept running without its socket")


async def test_the_relay_falls_back_to_its_own_cuga_when_the_server_cannot_start(folder: Path) -> None:
    env = _env(folder, FAKE_CUGA_NO_LISTEN="1")
    _, text = await _turn(env, folder, "one", turn="t1")
    # The per-relay CUGA knows the session, unlike the shared server.
    assert "session=pi-1" in text and text.endswith(": one")


def test_the_owner_settings_file_can_turn_sharing_off(tmp_path: Path) -> None:
    settings = tmp_path / "env"
    settings.write_text(
        "# CUGA_DAM_SHARED=1\nexport CUGA_DAM_SHARED='0'  # one CUGA per turn\n", encoding="utf-8"
    )
    assert owner_setting("CUGA_DAM_SHARED", settings) == "0"
    assert owner_setting("MISSING", settings) is None
    assert owner_setting("CUGA_DAM_SHARED", tmp_path / "absent") is None
