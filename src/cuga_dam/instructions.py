"""DAM channel instructions kept separate from MCP transport adaptation."""

from __future__ import annotations

import os
from pathlib import Path

ONBOARDING = "ONBOARDING.md"
_ATTACHED = "The kit's ONBOARDING.md, attached"


def kit_dir(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("CUGA_DAM_KIT_DIR") or Path.home() / "work")


def checkout_commit(directory: Path) -> str | None:
    """The commit a git checkout is at, read from .git without running git."""
    git = directory / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head or None
        ref = head.removeprefix("ref: ")
        loose = git / ref
        if loose.is_file():
            return loose.read_text(encoding="utf-8").strip() or None
        for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
            sha, _, name = line.partition(" ")
            if name == ref:
                return sha
    except OSError:
        return None
    return None


def with_onboarding(message: str, env: dict[str, str] | None = None) -> str:
    """Attach the kit's ONBOARDING.md to a message that asks for it.

    DAM's first-session briefing ends with "follow ONBOARDING.md" in the kit's
    checkout, and tells the agent to stop if the work directory holds no
    checkout. CUGA's file tools see only its conversation's own workspace, so
    without this it either reaches for the shell (which needs an approval, and
    a denied approval ends CUGA's turn) or decides the checkout is missing.
    The attachment says where the checkout is and at which commit, and which
    model CUGA runs on, since CUGA cannot see either otherwise.
    """
    if ONBOARDING not in message or _ATTACHED in message:
        return message
    env = os.environ if env is None else env
    directory = kit_dir(env)
    path = directory / ONBOARDING
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return message
    commit = checkout_commit(directory)
    where = f"at commit {commit}" if commit else "(its commit could not be read)"
    model = env.get("MODEL_NAME") or "unknown"
    return (
        f"{message}\n\n---\n"
        f"The kit's checkout is present in your work directory {directory}, {where}. Your file tools "
        "show only this conversation's own workspace (/workspace), not that directory, so do not "
        "look for the checkout there: an empty /workspace does not mean the seed failed. "
        f"You run on the model {model}.\n\n"
        f"{_ATTACHED} from {path}:\n\n{text}"
    )


def slack_tool_instructions(names: set[str]) -> str:
    """Tell CUGA how DAM delivers Slack turns when those tools are granted."""
    parts: list[str] = []
    if "mcp__platform_outbound__reply" in names:
        parts.append(
            "For Slack turns, plain answer text is not delivered. Follow the prompt's "
            "how-to-respond block using the CUGA tool names above: call "
            "mcp__platform_outbound__reply with threadTs when replying."
        )
        if "mcp__platform_outbound__no_reply_needed" in names:
            parts.append("Call mcp__platform_outbound__no_reply_needed when silence is appropriate.")
        parts.append("Do not end a Slack turn with only plain answer text.")
    if "mcp__platform_outbound__send_channel_message" in names:
        parts.append(
            "When explicitly asked to send a new top-level message to a connected Slack channel, "
            "call mcp__platform_outbound__send_channel_message with channel='slack' "
            "and text set to the message."
        )
        if "mcp__platform_outbound__describe_channel" in names:
            parts.append(
                "If the request names a Slack channel, first call "
                "mcp__platform_outbound__describe_channel with channel='slack'. "
                "Match the requested name (ignoring a leading '#') to exactly one "
                "chats[].title in the result, then pass that chat's id as chatId. "
                "If there is no unique match, ask for clarification without sending."
            )
        else:
            parts.append("For a named channel, set chatId to its ID.")
        parts.append(
            "For the agent's default chat, omit chatId. "
            "Use reply with threadTs for a thread response instead."
        )
    return " " + " ".join(parts) if parts else ""
