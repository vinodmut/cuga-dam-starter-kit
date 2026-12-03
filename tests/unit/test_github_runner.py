"""Keep the local GitHub approval extension on DAM's deployed runner."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cuga_dam.github import IssueDraft, _consume_issue_approval
from cuga_dam.runner import DamRunner

pytestmark = [pytest.mark.unit, pytest.mark.anyio]


@pytest.mark.parametrize("confirmed", [True, False])
async def test_runner_previews_issue_and_scopes_exact_approval(
    monkeypatch: pytest.MonkeyPatch, confirmed: bool
) -> None:
    import cuga.sdk
    import cuga_dam.runner as runner_module

    draft = IssueDraft("vmuthus/dam-agent-test", "Test issue", "Test body")
    posted: list[IssueDraft] = []
    agents: list[Any] = []

    class IssueAgent:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.snapshot = SimpleNamespace(
                next=("WaitForResponse",),
                values={
                    "hitl_action": {
                        "action_id": "tool_approval",
                        "description": "Review the GitHub issue draft before posting.",
                        "additional_data": {
                            "tool": {
                                "required_tools": ["github_create_issue"],
                                "full_code": (
                                    'result = await github_create_issue(title="Test issue", body="Test body")'
                                ),
                            }
                        },
                    }
                },
            )
            self.graph = SimpleNamespace(get_state=lambda _config: self.snapshot, aget_state=self._aget_state)
            agents.append(self)

        async def _aget_state(self, _config: Any) -> Any:
            return self.snapshot

        async def initialize(self) -> None:
            pass

        async def invoke(self, message: str | None, **kwargs: Any) -> Any:
            response = kwargs.get("action_response")
            if response is not None:
                if response.confirmed:
                    _consume_issue_approval(draft)
                    posted.append(draft)
                else:
                    with pytest.raises(PermissionError):
                        _consume_issue_approval(draft)
                self.snapshot = SimpleNamespace(next=(), values={})
            return SimpleNamespace(answer="answer", error=None)

        async def aclose(self) -> None:
            pass

    monkeypatch.setenv("CUGA_DAM_GITHUB_REPOSITORY", draft.repository)
    monkeypatch.delenv("CUGA_FOLDER", raising=False)
    monkeypatch.setattr(cuga.sdk, "CugaAgent", IssueAgent)
    monkeypatch.setattr(runner_module, "effective_mcp_servers", lambda servers: list(servers))
    runner = DamRunner()
    try:
        pending = [event async for event in runner.run("create issue", context_id="ctx")]
        assert pending[0].name == "input_required"
        assert "Repository: vmuthus/dam-agent-test" in pending[0].data["text"]
        assert "Title: Test issue" in pending[0].data["text"]
        assert "Body:\nTest body" in pending[0].data["text"]
        assert agents[0].kwargs["tools"][0].name == "github_create_issue"

        stale = [
            event
            async for event in runner.run(
                "create issue", context_id="ctx", approval={"action_id": "stale", "confirmed": True}
            )
        ]
        assert stale[0].name == "error"
        assert posted == []

        resumed = [
            event
            async for event in runner.run(
                "create issue",
                context_id="ctx",
                approval={"action_id": "tool_approval", "confirmed": confirmed},
            )
        ]
        assert resumed[0].name == "final_answer"
        assert posted == ([draft] if confirmed else [])
        with pytest.raises(PermissionError):
            _consume_issue_approval(draft)
    finally:
        await runner.shutdown()
