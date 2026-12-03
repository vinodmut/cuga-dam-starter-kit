"""Narrow, opt-in GitHub issue tool for CUGA on DAM.

The tool exists only when CUGA_DAM_GITHUB_REPOSITORY names one owner/repo.
CUGA_DAM_GITHUB_API_URL picks the API host (default https://api.github.com;
GitHub Enterprise is e.g. https://api.github.ibm.com).
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
import re
from typing import Iterator


_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
DEFAULT_API_URL = "https://api.github.com"


def github_api_url(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    url = (env.get("CUGA_DAM_GITHUB_API_URL") or DEFAULT_API_URL).rstrip("/")
    if not url.startswith("https://"):
        raise ValueError("CUGA_DAM_GITHUB_API_URL must be an https:// URL")
    return url


def github_web_url(api_url: str) -> str:
    """The web host for an API URL: api.github.com -> github.com, api.<ghe> -> <ghe>."""
    host = api_url.removeprefix("https://").split("/", 1)[0]
    if host.startswith("api."):
        host = host[len("api.") :]
    return f"https://{host}"


def github_token(api_url: str, env: dict[str, str] | None = None) -> str | None:
    """github.com uses GH_TOKEN; DAM renames an Enterprise connection's token GH_ENTERPRISE_TOKEN."""
    env = os.environ if env is None else env
    if api_url == DEFAULT_API_URL:
        return env.get("GH_TOKEN") or None
    return env.get("GH_ENTERPRISE_TOKEN") or env.get("GH_TOKEN") or None


@dataclass(frozen=True)
class IssueDraft:
    repository: str
    title: str
    body: str


@dataclass
class _IssueApproval:
    draft: IssueDraft
    used: bool = False


_approved_issue: ContextVar[_IssueApproval | None] = ContextVar("cuga_dam_approved_issue", default=None)


def issue_draft_from_code(code: str, repository: str) -> IssueDraft:
    """Read the literal issue arguments that the human will approve.

    Dynamic arguments cannot be reviewed accurately before execution, so they
    are rejected. Native model tool calls are converted to literal Python by
    the CUGA ACP adapter before the Tool Approval policy sees them.
    """
    if not _REPOSITORY.fullmatch(repository):
        raise ValueError("Invalid configured GitHub repository")
    try:
        parsed = ast.parse(code)
    except SyntaxError as exc:
        raise ValueError("Pending issue code is invalid") from exc
    calls = [
        node
        for node in ast.walk(parsed)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "github_create_issue"
    ]
    if len(calls) != 1:
        raise ValueError("Approval requires exactly one github_create_issue call")
    call = calls[0]
    if len(call.args) > 2 or any(keyword.arg not in {"title", "body"} for keyword in call.keywords):
        raise ValueError("Issue title and body must be literal arguments")
    arguments = dict(zip(("title", "body"), call.args))
    for keyword in call.keywords:
        if keyword.arg in arguments:
            raise ValueError("Duplicate issue argument")
        arguments[keyword.arg] = keyword.value
    if set(arguments) != {"title", "body"}:
        raise ValueError("Approval requires an issue title and body")
    try:
        title = ast.literal_eval(arguments["title"])
        body = ast.literal_eval(arguments["body"])
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError) as exc:
        raise ValueError("Issue title and body must be literal strings") from exc
    if not isinstance(title, str) or not title.strip() or not isinstance(body, str):
        raise ValueError("Issue title and body must be literal strings")
    return IssueDraft(repository=repository, title=title.strip(), body=body)


@contextmanager
def approved_issue_once(draft: IssueDraft) -> Iterator[None]:
    """Scope one approved issue to the current ACP resume invocation."""
    token = _approved_issue.set(_IssueApproval(draft))
    try:
        yield
    finally:
        _approved_issue.reset(token)


def _consume_issue_approval(draft: IssueDraft) -> None:
    approval = _approved_issue.get()
    if approval is None or approval.used or approval.draft != draft:
        raise PermissionError("GitHub issue creation requires approval for this exact draft")
    approval.used = True


def configured_issue_tool():
    """Return a tool pinned to the repository configured for this deployment."""
    repository = os.environ["CUGA_DAM_GITHUB_REPOSITORY"]
    if not _REPOSITORY.fullmatch(repository):
        raise ValueError("CUGA_DAM_GITHUB_REPOSITORY must be owner/repo")

    api_url = github_api_url()
    web_url = github_web_url(api_url)

    import httpx
    from langchain_core.tools import tool

    async def create_issue(title: str, body: str) -> str:
        """Create an issue in the configured GitHub repository."""
        if not title.strip():
            raise ValueError("Issue title must not be empty")

        normalized_title = title.strip()
        _consume_issue_approval(IssueDraft(repository, normalized_title, body))

        token = github_token(api_url)
        if not token:
            raise RuntimeError(f"No GitHub connection for {web_url} is granted to this agent")

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{api_url}/repos/{repository}/issues",
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {token}",
                    },
                    json={"title": normalized_title, "body": body},
                )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"GitHub issue creation failed (HTTP {exc.response.status_code})") from None
        except httpx.RequestError:
            raise RuntimeError("GitHub issue creation request failed") from None

        issue = response.json()
        number = issue.get("number")
        url = issue.get("html_url")
        if not isinstance(number, int) or not isinstance(url, str):
            raise RuntimeError("GitHub returned an invalid issue response")
        return f"Created issue #{number}: {url}"

    return tool(
        "github_create_issue",
        description=(
            f"Create one issue in {web_url}/{repository}/issues. "
            "This writes to GitHub after human approval. Supply literal title and body strings "
            "so the exact draft can be shown for review."
        ),
    )(create_issue)
