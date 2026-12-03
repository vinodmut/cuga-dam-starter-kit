"""Prepare CUGA's workspace before each ACP server start (port of prepare-workspace.sh)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

POLICIES = Path(__file__).with_name("policies")
SHELL_POLICY = "shell-command-approval.md"
GITHUB_POLICY = "github-issue-approval.md"


class WorkspaceError(RuntimeError):
    """The workspace holds something CUGA must not overwrite."""


def _copy_once(name: str, folder: Path) -> None:
    # An owner may edit a policy after creation; never overwrite it.
    target = folder / "tool_approvals" / name
    if not target.exists():
        shutil.copyfile(POLICIES / name, target)


def prepare(env: dict[str, str] | None = None, home: Path | None = None) -> Path:
    """Create CUGA's folders, seed the approval policies and link DAM's skills.

    Returns the CUGA folder. Raises WorkspaceError when the skills path exists
    and is not the link this kit makes.
    """
    env = dict(os.environ if env is None else env)
    home = home or Path.home()
    folder = Path(env.get("CUGA_FOLDER") or home / "work" / ".cuga")
    dbs = Path(env.get("CUGA_DBS_DIR") or folder / "dbs")
    for path in (folder, dbs, folder / "tool_approvals"):
        path.mkdir(parents=True, exist_ok=True)

    _copy_once(SHELL_POLICY, folder)
    if env.get("CUGA_DAM_GITHUB_REPOSITORY"):
        _copy_once(GITHUB_POLICY, folder)

    # DAM installs skills under ~/.agents/skills. CUGA's "agents" skills root
    # resolves to a sibling of CUGA_FOLDER, so link that sibling to DAM's directory.
    skills = home / ".agents"
    link = folder.parent / ".agents"
    if link.is_symlink():
        if Path(os.readlink(link)) != skills:
            raise WorkspaceError(f"{link} points somewhere other than DAM's skill directory {skills}")
    elif link.exists():
        raise WorkspaceError(f"{link} exists and is not a link to DAM's skill directory {skills}")
    else:
        link.symlink_to(skills)
    return folder


def main() -> int:
    try:
        prepare()
    except WorkspaceError as exc:
        print(f"cuga-dam: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
