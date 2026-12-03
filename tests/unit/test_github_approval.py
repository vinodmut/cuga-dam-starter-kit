"""The DAM issue tool only posts the exact draft approved by the ACP user."""

from __future__ import annotations

from pathlib import Path

import pytest

from cuga_dam.github import (
    IssueDraft,
    approved_issue_once,
    configured_issue_tool,
    issue_draft_from_code,
)

pytestmark = [pytest.mark.unit, pytest.mark.anyio]

REPOSITORY = "vmuthus/dam-agent-test"


@pytest.mark.unit
def test_image_policy_targets_only_the_issue_tool() -> None:
    from cuga.backend.cuga_graph.policy.folder_loader import (
        create_tool_approval_from_markdown,
        parse_markdown_with_frontmatter,
    )

    path = Path(__file__).parents[2] / "src/cuga_dam/policies/github-issue-approval.md"
    frontmatter, content = parse_markdown_with_frontmatter(str(path))
    policy = create_tool_approval_from_markdown(str(path), frontmatter, content)

    assert policy.enabled is True
    assert policy.required_tools == ["github_create_issue"]
    assert policy.auto_approve_after is None


@pytest.mark.unit
def test_issue_draft_reads_literal_arguments_for_review() -> None:
    draft = issue_draft_from_code(
        'result = await github_create_issue(title=" Test issue ", body="First line\\nSecond line")',
        REPOSITORY,
    )

    assert draft == IssueDraft(REPOSITORY, "Test issue", "First line\nSecond line")


@pytest.mark.unit
@pytest.mark.parametrize(
    "code",
    [
        'await github_create_issue(title=title, body="body")',
        'await github_create_issue(title="one", body="body"); await github_create_issue(title="two", body="body")',
        'await github_create_issue(title="one", body="body", **kwargs)',
        'await github_create_issue(title="one", body="body"',
    ],
)
def test_issue_draft_rejects_unreviewable_code(code: str) -> None:
    with pytest.raises(ValueError):
        issue_draft_from_code(code, REPOSITORY)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("api_url", "token_env", "expected_token", "expected_api"),
    [
        (None, {"GH_TOKEN": "local-test-token"}, "local-test-token", "https://api.github.com"),
        (
            None,
            {"GH_TOKEN": "github-com-test-token", "GH_ENTERPRISE_TOKEN": "enterprise-test-token"},
            "github-com-test-token",
            "https://api.github.com",
        ),
        (
            "https://api.github.ibm.com/",
            {"GH_TOKEN": "github-com-test-token", "GH_ENTERPRISE_TOKEN": "enterprise-test-token"},
            "enterprise-test-token",
            "https://api.github.ibm.com",
        ),
    ],
)
async def test_tool_denies_without_approval_and_consumes_exact_approval_once(
    monkeypatch: pytest.MonkeyPatch,
    api_url: str | None,
    token_env: dict[str, str],
    expected_token: str,
    expected_api: str,
) -> None:
    import httpx

    posts: list[dict] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"number": 3, "html_url": "https://github.ibm.com/vmuthus/dam-agent-test/issues/3"}

    class FakeClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            pass

        async def post(self, url: str, **kwargs):
            posts.append(
                {"url": url, "json": kwargs["json"], "authorization": kwargs["headers"]["Authorization"]}
            )
            return FakeResponse()

    monkeypatch.setenv("CUGA_DAM_GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GH_ENTERPRISE_TOKEN", raising=False)
    monkeypatch.delenv("CUGA_DAM_GITHUB_API_URL", raising=False)
    if api_url is not None:
        monkeypatch.setenv("CUGA_DAM_GITHUB_API_URL", api_url)
    for name, value in token_env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    tool = configured_issue_tool()

    with pytest.raises(PermissionError):
        await tool.coroutine(title="Test issue", body="Body")
    assert posts == []

    with approved_issue_once(IssueDraft(REPOSITORY, "Test issue", "Body")):
        with pytest.raises(PermissionError):
            await tool.coroutine(title="Changed title", body="Body")
        assert await tool.coroutine(title="Test issue", body="Body") == (
            "Created issue #3: https://github.ibm.com/vmuthus/dam-agent-test/issues/3"
        )
        with pytest.raises(PermissionError):
            await tool.coroutine(title="Test issue", body="Body")

    assert posts == [
        {
            "url": f"{expected_api}/repos/{REPOSITORY}/issues",
            "json": {"title": "Test issue", "body": "Body"},
            "authorization": f"Bearer {expected_token}",
        }
    ]


@pytest.mark.unit
def test_tool_refuses_a_non_https_api_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CUGA_DAM_GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.setenv("CUGA_DAM_GITHUB_API_URL", "http://api.github.com")
    with pytest.raises(ValueError):
        configured_issue_tool()
