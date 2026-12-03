"""The kit definition, install script, launcher, workspace prep and Pi MCP config."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[2]


def _kit() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load((ROOT / "kit.yaml").read_text(encoding="utf-8"))


def test_kit_runs_on_the_base_image_with_pi_and_installs_cuga() -> None:
    kit = _kit()
    assert "image" not in kit
    assert kit["harnesses"] == ["pi"]
    assert kit["providers"] == ["curve-bender"]
    assert kit["install"] == {"command": "bash scripts/install.sh"}
    assert kit["seed"] == {"self": True, "into": "work"}
    # The model router names the connection itself; the old workaround must stay gone.
    assert "requireConnectionAddress" not in kit
    assert not any(e["name"].startswith("DYNACONF_AGENT__") for e in kit.get("env", []))
    assert set(kit["resources"]) <= {"storage", "note"}
    assert all(s["enabled"] is False for s in kit["schedules"])


def test_kit_matches_dams_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema_path = os.environ.get("DAM_KIT_SCHEMA")
    if not schema_path or not Path(schema_path).is_file():
        pytest.skip("set DAM_KIT_SCHEMA to a copy of dam's helm/starter-kits/kit.schema.json")
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    jsonschema.validate(_kit(), schema)
    known = set(schema["properties"])
    assert set(_kit()) <= known, f"keys DAM would ignore: {set(_kit()) - known}"


def test_install_pins_a_full_commit_and_rebuilds_cuga() -> None:
    script = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    commit = next(line for line in script.splitlines() if line.startswith("CUGA_COMMIT="))
    sha = commit.split(":-", 1)[1].rstrip('}"')
    assert len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)
    assert "--reinstall-package cuga" in script
    assert "HF_HUB_OFFLINE=0" in script
    assert 'if [ ! -e "$owner_env" ]' in script
    exclusions = (ROOT / "scripts" / "cuga-exclusions.txt").read_text(encoding="utf-8").split()
    assert {"torch", "docling", "transformers", "opencv-python"} <= set(exclusions)


def test_install_script_and_launchers_parse() -> None:
    subprocess.run(["bash", "-n", str(ROOT / "scripts" / "install.sh")], check=True)
    for tool in ("cuga-dam-acp", "cuga-dam-relay", "cuga-chat", "cuga-python"):
        path = ROOT / "scripts" / tool
        assert os.access(path, os.X_OK), f"{tool} must be executable"
        subprocess.run(["sh", "-n", str(path)], check=True)


def _launcher_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "CUGA_DAM_ROOT": "/opt/root", **extra}


def _print_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    out = subprocess.run(
        ["sh", str(ROOT / "scripts" / "cuga-dam-acp"), "--print-env"],
        env=_launcher_env(tmp_path, **extra),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


def test_launcher_points_cuga_at_the_model_router(tmp_path: Path) -> None:
    env = _print_env(
        tmp_path,
        PLATFORM_MODEL_ROUTER_URL="http://127.0.0.1:24180/",
        PLATFORM_PREFERRED_MODEL="cb/preferred",
        CUGA_DAM_MODEL="cb/chosen",
        CUGA_DAM_SESSION_ID="sess-1",
    )
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:24180/v1"
    assert env["OPENAI_API_KEY"] == "platform:conn:router"
    assert env["MODEL_NAME"] == "cb/chosen"
    assert env["CUGA_DAM_SESSION_ID"] == "sess-1"
    assert env["AGENT_SETTING_CONFIG"] == "/opt/root/settings.dam.toml"
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["CUGA_FOLDER"] == f"{tmp_path}/work/.cuga"
    assert env["PYTHONPATH"].startswith("/opt/root/lib")


def test_launcher_falls_back_to_the_preferred_model_and_keeps_set_values(tmp_path: Path) -> None:
    env = _print_env(
        tmp_path,
        PLATFORM_MODEL_ROUTER_URL="http://router",
        PLATFORM_PREFERRED_MODEL="cb/preferred",
        CUGA_FOLDER="/data/cuga",
    )
    assert env["MODEL_NAME"] == "cb/preferred"
    assert env["CUGA_FOLDER"] == "/data/cuga"
    assert env["CUGA_DBS_DIR"] == "/data/cuga/dbs"


def test_launcher_reads_the_owner_env_file(tmp_path: Path) -> None:
    owner = tmp_path / ".config" / "cuga-dam" / "env"
    owner.parent.mkdir(parents=True)
    owner.write_text(
        "CUGA_DAM_MODEL=cb/pinned\nCUGA_DAM_GITHUB_REPOSITORY=acme/tools\n"
        "CUGA_LLM_HTTP_TIMEOUT=300\nDYNACONF_ADVANCED_FEATURES__CUGA_LITE_MAX_STEPS=150\n",
        encoding="utf-8",
    )
    env = _print_env(tmp_path, PLATFORM_MODEL_ROUTER_URL="http://router", CUGA_DAM_MODEL="cb/chosen")
    assert env["MODEL_NAME"] == "cb/pinned"
    assert env["CUGA_DAM_GITHUB_REPOSITORY"] == "acme/tools"
    # Every CUGA setting the owner file sets is shown, so a setup script can check it.
    assert env["CUGA_LLM_HTTP_TIMEOUT"] == "300"
    assert env["DYNACONF_ADVANCED_FEATURES__CUGA_LITE_MAX_STEPS"] == "150"
    assert env["DYNACONF_ADVANCED_FEATURES__ENABLE_SHELL_TOOL"] == "true"


def test_launcher_refuses_to_start_without_the_router(tmp_path: Path) -> None:
    result = subprocess.run(
        ["sh", str(ROOT / "scripts" / "cuga-dam-acp")],
        env=_launcher_env(tmp_path),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 78
    assert "model router" in result.stderr


def test_settings_send_router_headers_and_never_pin_a_model() -> None:
    import tomllib

    settings = tomllib.loads((ROOT / "config" / "settings.dam.toml").read_text(encoding="utf-8"))
    roles = settings["agent"]
    assert set(roles) == {"planner", "chat", "final_answer", "code", "qa", "action"}
    for role in roles.values():
        model = role["model"]
        assert model["platform"] == "openai"
        assert "model" not in model and "base_url" not in model
        assert model["default_headers"] == {
            "X-Platform-Harness": "pi",
            "x-platform-session": "$CUGA_DAM_SESSION_ID",
        }


def test_workspace_seeds_policies_once_and_links_dams_skills(tmp_path: Path) -> None:
    from cuga_dam.workspace import prepare

    folder = prepare({"CUGA_FOLDER": str(tmp_path / "work" / ".cuga")}, home=tmp_path)
    policy = folder / "tool_approvals" / "shell-command-approval.md"
    assert policy.is_file()
    assert not (folder / "tool_approvals" / "github-issue-approval.md").exists()
    assert os.readlink(tmp_path / "work" / ".agents") == str(tmp_path / ".agents")

    policy.write_text("edited", encoding="utf-8")
    prepare({"CUGA_FOLDER": str(folder), "CUGA_DAM_GITHUB_REPOSITORY": "acme/tools"}, home=tmp_path)
    assert policy.read_text(encoding="utf-8") == "edited"
    assert (folder / "tool_approvals" / "github-issue-approval.md").is_file()


def test_workspace_refuses_a_foreign_skills_path(tmp_path: Path) -> None:
    from cuga_dam.workspace import WorkspaceError, prepare

    (tmp_path / "work").mkdir()
    (tmp_path / "work" / ".agents").mkdir()
    with pytest.raises(WorkspaceError):
        prepare({"CUGA_FOLDER": str(tmp_path / "work" / ".cuga")}, home=tmp_path)


def _pi_config(tmp_path: Path, servers: dict) -> Path:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


def test_pi_mcp_servers_expand_the_session_ref(tmp_path: Path) -> None:
    pytest.importorskip("acp")
    from cuga_dam.mcp_tools import pi_mcp_servers

    path = _pi_config(
        tmp_path,
        {
            "platform-outbound": {
                "type": "http",
                "url": "http://dam/mcp",
                "headers": {"x-platform-session-ref": "${PLATFORM_SESSION_REF}"},
                "exposure": "direct",
                "timeout": 60,
            },
            "local-tool": {"command": "node", "args": ["server.js"]},
        },
    )
    servers = pi_mcp_servers(path, {"PLATFORM_SESSION_REF": " ref-123 "})
    assert [(s.name, s.type, s.url) for s in servers] == [("platform-outbound", "http", "http://dam/mcp")]
    assert [(h.name, h.value) for h in servers[0].headers] == [("x-platform-session-ref", "ref-123")]


@pytest.mark.parametrize("ref", [None, "", " "])
def test_pi_mcp_servers_skip_an_entry_whose_variable_is_unset_or_blank(
    tmp_path: Path, ref: str | None
) -> None:
    pytest.importorskip("acp")
    from cuga_dam.mcp_tools import pi_mcp_servers

    path = _pi_config(
        tmp_path,
        {
            "platform-outbound": {
                "type": "http",
                "url": "http://dam/mcp",
                "headers": {"x-platform-session-ref": "${PLATFORM_SESSION_REF}"},
            },
            "plain": {"type": "sse", "url": "http://other/sse"},
        },
    )
    env = {} if ref is None else {"PLATFORM_SESSION_REF": ref}
    assert [s.name for s in pi_mcp_servers(path, env)] == ["plain"]


def test_pi_mcp_servers_tolerate_a_missing_file(tmp_path: Path) -> None:
    from cuga_dam.mcp_tools import pi_mcp_servers

    assert pi_mcp_servers(tmp_path / "absent.json", {}) == []


def test_pi_extension_relays_through_the_installed_relay() -> None:
    source = (ROOT / "pi" / "extensions" / "cuga-relay" / "index.ts").read_text(encoding="utf-8")
    assert 'pi.registerProvider("cuga"' in source
    assert "before_agent_start" in source and "agent_settled" in source
    assert ".local/share/cuga-dam/bin/cuga-dam-relay" in source
    assert 'selected?.provider === "platform"' in source


def test_wrappers_find_their_install_from_their_own_path_not_home(tmp_path: Path) -> None:
    # CUGA's shell runs commands with HOME set to the conversation workspace, so the
    # wrappers on the harness PATH must not locate the install through $HOME.
    root = tmp_path / "home" / ".local" / "share" / "cuga-dam"
    (root / "bin").mkdir(parents=True)
    (root / "venv" / "bin").mkdir(parents=True)
    fake_python = root / "venv" / "bin" / "python"
    fake_python.write_text('#!/bin/sh\necho "python $PYTHONPATH $*"\n', encoding="utf-8")
    fake_python.chmod(0o755)
    wrapper = root / "bin" / "cuga-python"
    wrapper.write_text((ROOT / "scripts" / "cuga-python").read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    on_path = tmp_path / "aube-bin"
    on_path.mkdir()
    (on_path / "cuga-python").symlink_to(wrapper)

    workspace = tmp_path / "conversation-workspace"
    workspace.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(workspace)}
    out = subprocess.run(
        [str(on_path / "cuga-python"), "reqctl.py"], env=env, capture_output=True, text=True, check=True
    ).stdout
    real_root = root.resolve()
    assert out.strip() == f"python {real_root}/lib reqctl.py"
