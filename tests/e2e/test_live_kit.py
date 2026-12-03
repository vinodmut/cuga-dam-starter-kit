"""Live check of the kit on DAM: create an agent from the pushed kit and talk to CUGA.

Needs the `dam` CLI logged in, and creates (then deletes) a real agent. Run by hand:

    CUGA_DAM_E2E=1 uv run pytest -m e2e tests/e2e -s

It posts nothing to Slack and binds no channel.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import time

import pytest

pytestmark = pytest.mark.e2e

KIT = os.environ.get("CUGA_DAM_KIT_URL", "https://github.com/vinodmut/cuga-dam-starter-kit")


def _dam(*args: str, timeout: int = 600, check: bool = True) -> str:
    result = subprocess.run(["dam", *args], capture_output=True, text=True, timeout=timeout)
    output = "\n".join(line for line in result.stdout.splitlines() if not line.startswith("warning: CLI"))
    if check and result.returncode != 0:
        raise AssertionError(f"dam {' '.join(args)} failed ({result.returncode}):\n{output}\n{result.stderr}")
    return output


def _session(output: str) -> str:
    match = re.search(r"^session: (\S+)", output, re.MULTILINE)
    assert match, output
    return match.group(1)


@pytest.fixture(scope="module")
def agent():
    if os.environ.get("CUGA_DAM_E2E") != "1" or shutil.which("dam") is None:
        pytest.skip("set CUGA_DAM_E2E=1 and log in with the dam CLI to run the live check")
    commit = json.loads(_dam("kit", "show", KIT, "--json"))["kit"]["version"]
    name = f"cuga-kit-e2e-{time.strftime('%Y%m%d%H%M%S')}"
    _dam("agent", "create", name, "--kit", KIT, "--commit", commit, "--wait", "--timeout", "1200")
    try:
        if "PROVIDERS:          <none>" in _dam("agent", "get", name):
            pytest.fail("the kit did not grant a model provider")
        yield name
    finally:
        _dam("agent", "delete", name, "-y", check=False)


def test_cuga_answers_remembers_uses_dam_tools_and_asks_before_shell(agent: str) -> None:
    token = str(random.randint(1000, 9999))
    first = _dam("run", agent, "--timeout", "600", "-p", f"Reply with exactly: CUGA-OK {token}")
    assert f"CUGA-OK {token}" in first
    session = _session(first)

    inbound = _dam("ssh", "connect", agent, "--", "-o", "BatchMode=yes", "cat ~/work/.cuga/acp-inbound.jsonl")
    assert token in inbound, "CUGA did not receive the turn"

    tools = _dam(
        "run",
        agent,
        "--timeout",
        "600",
        "-p",
        "Call mcp__platform_outbound__list_schedules and tell me the names of this agent's schedules.",
    )
    assert "cuga-acp-weekly-self-check" in tools

    started = _dam(
        "run", agent, "--async", "-p", f"Run this shell command and tell me its output: echo APPROVE-{token}"
    )
    shell_session = _session(started)
    approval = None
    for _ in range(60):
        listing = _dam("approval", "list", agent)
        approval = next(
            (w for w in listing.split() if w.startswith("acpnative:") and shell_session in w), None
        )
        if approval:
            break
        time.sleep(5)
    assert approval, "no approval appeared for the shell command"
    _dam("approval", "approve", "--once", approval)
    for _ in range(60):
        result = _dam("run", "get", agent, shell_session, timeout=120)
        if "still running" not in result:
            break
        time.sleep(5)
    assert f"APPROVE-{token}" in result

    _dam("agent", "restart", agent, "--wait", "--timeout", "900", timeout=960)
    after = _dam(
        "run", agent, "--session", session, "--timeout", "600", "-p", "What did I ask you to reply with?"
    )
    assert "stopReason: end_turn" in after
    # The answer's quality is the model's; what the kit owns is that CUGA reloaded
    # the conversation: the relay still maps the session, and CUGA's transcript
    # holds both turns.
    mapped = _dam(
        "ssh",
        "connect",
        agent,
        "--",
        "-o",
        "BatchMode=yes",
        "~/.local/share/aube/bin/cuga-dam-relay sessions --json",
    )
    assert session in mapped
    transcript = _dam(
        "ssh",
        "connect",
        agent,
        "--",
        "-o",
        "BatchMode=yes",
        "~/.local/share/aube/bin/cuga-python -c \"import sqlite3,os; db=sqlite3.connect(os.path.expanduser("
        "'~/work/.cuga/acp-sessions.sqlite3')); print([r[0] for r in db.execute("
        "'SELECT text FROM messages ORDER BY rowid')])\"",
    )
    assert f"CUGA-OK {token}" in transcript and "What did I ask you to reply with?" in transcript
