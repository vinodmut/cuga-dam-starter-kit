"""DAM's onboarding briefing reaches CUGA with the kit's ONBOARDING.md attached."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cuga_dam.instructions import with_onboarding

pytestmark = pytest.mark.unit

BRIEFING = "You were created from the CUGA starter kit. Follow ONBOARDING.md in the checkout."


def _kit(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "ONBOARDING.md").write_text("1. Say hello.\n", encoding="utf-8")
    return {"CUGA_DAM_KIT_DIR": str(tmp_path), "MODEL_NAME": "cb/test-model"}


def test_briefing_gets_the_file_and_the_model(tmp_path: Path) -> None:
    message = with_onboarding(BRIEFING, _kit(tmp_path))
    assert message.startswith(BRIEFING)
    assert "1. Say hello." in message
    assert "You run on the model cb/test-model." in message
    assert str(tmp_path / "ONBOARDING.md") in message


def test_attachment_is_added_once(tmp_path: Path) -> None:
    env = _kit(tmp_path)
    once = with_onboarding(BRIEFING, env)
    assert with_onboarding(once, env) == once


@pytest.mark.parametrize("message", ["What is the time?", "Read README.md"])
def test_other_messages_are_unchanged(tmp_path: Path, message: str) -> None:
    assert with_onboarding(message, _kit(tmp_path)) == message


def test_missing_file_leaves_the_message_alone(tmp_path: Path) -> None:
    assert with_onboarding(BRIEFING, {"CUGA_DAM_KIT_DIR": str(tmp_path)}) == BRIEFING


def test_the_kits_onboarding_names_cugas_completion_tool() -> None:
    text = (Path(__file__).parents[2] / "ONBOARDING.md").read_text(encoding="utf-8")
    assert "mcp__platform_outbound__mark_onboarding_complete" in text
    assert "Do not use the shell" in text


@pytest.mark.anyio
async def test_runner_attaches_onboarding_but_not_on_an_approval_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pytest.importorskip("cuga.backend.server.acp.runner")
    from cuga.backend.server.acp.runner import StdioCugaRunner

    from cuga_dam.runner import DamRunner

    for name, value in _kit(tmp_path).items():
        monkeypatch.setenv(name, value)
    seen: list[str] = []

    async def fake_run(self: Any, message: str, context_id: str | None = None, approval: Any = None):
        seen.append(message)
        if False:
            yield None

    monkeypatch.setattr(StdioCugaRunner, "run", fake_run)
    runner = DamRunner()
    [event async for event in runner.run(BRIEFING, context_id="ctx")]
    [event async for event in runner.run(BRIEFING, context_id="ctx", approval={"confirmed": False})]

    assert "1. Say hello." in seen[0]
    assert seen[1] == BRIEFING
