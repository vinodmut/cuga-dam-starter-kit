# CUGA starter kit for DAM

This starter kit creates a general-purpose [CUGA](https://github.com/cuga-project/cuga-agent) agent on [DAM](https://github.com/dam-agents/dam). It runs on DAM's base image, with no image of its own: the kit installs CUGA into the agent's home, and DAM's built-in Pi harness hands every turn to CUGA. The kit also adds an onboarding prompt, optional GitHub and Slack setup, and a disabled example schedule.

## How it works

DAM runs every chat, Slack and schedule turn on one of its built-in harnesses, and a kit cannot add its own harness without an image. So this kit uses Pi as a relay:

```
DAM session ─ACP→ Pi ─(kit's Pi extension)→ cuga-dam-relay ─ACP→ cuga-dam-acp (CUGA) ─→ DAM model router
```

- **The Pi extension** (`pi/extensions/cuga-relay`) registers CUGA as a model, `cuga/relay`, and switches to it for each run, so Pi makes no model call of its own. After the run it restores the session's model, so DAM's model picker keeps working, and it tells CUGA which model was picked.
- **The relay** (`cuga-dam-relay`, in `src/cuga_dam/relay.py`) connects to the agent's warm CUGA server (`src/cuga_dam/server.py`, on a socket in `~/work/.cuga/run/`), starting it if none is running, and passes it the session's DAM tools from Pi's MCP config, the session-scoped `platform-outbound` server included. Pi closes a session's process soon after each turn; the server outlives it, so the next turn finds CUGA warm. It maps each DAM session to a CUGA session in `~/work/.cuga/relay-sessions.sqlite3`, so a later turn, a restart or the next Slack message continues the same CUGA conversation.
- **CUGA** keeps its checkpoints and transcripts in `~/work/.cuga`. It calls models through DAM's model router, which adds the provider's credential; the agent only ever holds the router's placeholder key.
- **Approvals.** When CUGA wants to run a shell command (or create a GitHub issue), the request reaches DAM as an approval that shows the exact code. **Approve it once**: in the CLI, `dam approval approve --once <id>`. A bare `approve` asks for a permanent rule, which this kind of request cannot take, so it counts as a denial.

The install (`scripts/install.sh`) puts everything in the home, which survives restarts and image updates:

| Path | What |
| --- | --- |
| `~/.local/share/cuga-dam/` | a Python 3.12, CUGA's source and venv, the embedding model, the `cuga_dam` integration and `settings.dam.toml` |
| `~/.pi/agent/extensions/cuga-relay/` | the Pi extension |
| `~/.local/share/aube/bin/` | `cuga-dam-acp`, `cuga-dam-relay`, `cuga-chat`, `cuga-python` on the harness PATH |
| `~/.config/cuga-dam/env` | the owner's settings, created once and never overwritten |

CUGA comes from [`vinodmut/cuga-agent`, branch `feat/dam-acp-hooks`](https://github.com/vinodmut/cuga-agent/tree/feat/dam-acp-hooks), pinned to one commit in `install.sh`. That branch adds the generic ACP hooks this integration needs to CUGA v0.4.5: an injectable agent factory and observers, a session store for `session/list` and `session/load`, per-session MCP servers, the pending code in permission requests, and a fix for MCP tools whose schema is a JSON Schema dict. The install leaves out the document, vision and GPU stacks a text agent never loads (`scripts/cuga-exclusions.txt`). It takes under a minute and about 1 GB of disk.

## Create an agent

1. Open [the linked kit in DAM](https://dam.res.ibm.com/starter-kits/link/vinodmut/cuga-dam-starter-kit), or paste `https://github.com/vinodmut/cuga-dam-starter-kit` into **Starter kits**. Review the install command, the open network preset and the disabled schedule.
2. Name the agent and give it a model provider that serves Pi; the kit prefers CurveBender. GitHub access is optional. A Slack channel binding is optional and can be added later.
3. Create the agent. DAM seeds this repository into `~/work`, runs the install, and opens an onboarding session guided by [ONBOARDING.md](ONBOARDING.md).

From the CLI:

```sh
dam kit show https://github.com/vinodmut/cuga-dam-starter-kit      # prints the commit to create from
dam agent create <agent> --kit https://github.com/vinodmut/cuga-dam-starter-kit --commit <sha> --wait
dam agent get <agent>                                               # PROVIDERS should name one
```

If `PROVIDERS` is empty, grant one: `dam agent update <agent> --provider <connection>`. CUGA refuses to start without DAM's model router.

## Verify

```sh
dam run <agent> -p 'Reply with exactly: CUGA-OK 4821'
dam run <agent> --session <session> -p 'What number did I give you? Reply with just the number.'
dam run <agent> -p 'Call mcp__platform_outbound__list_schedules and tell me how many schedules this agent has.'
dam run <agent> --async -p 'Run this shell command and tell me its output: echo hello'
dam approval list <agent>          # then: dam approval approve --once <id>
```

To see what ran, `dam ssh connect <agent>` and look at `~/work/.cuga/acp-inbound.jsonl` (what CUGA received), `~/work/.cuga/relay.log` and `~/work/.cuga/cuga-acp.log`, or run `cuga-dam-relay sessions`. `cuga-chat` opens CUGA's own terminal console, without Pi.

## Settings

Edit `~/.config/cuga-dam/env`; CUGA reads it each time it starts.

- `CUGA_DAM_MODEL=cb/<model>` pins CUGA to one model instead of the session's.
- `CUGA_DAM_GITHUB_REPOSITORY=owner/repo` turns on the `github_create_issue` tool for that one repository; every issue needs approval. `CUGA_DAM_GITHUB_API_URL` picks the host (default `https://api.github.com`; for GitHub Enterprise, e.g. `https://api.github.ibm.com`). Grant the matching GitHub connection.

CUGA's own settings (`CUGA_FOLDER`, `DYNACONF_*` features) have defaults in `cuga-dam-acp`; a value set in the agent's env or the owner file wins. Install skills with `dam skill install`: CUGA sees DAM's skill directory through the `~/work/.agents` link.

## Sizing

One shared CUGA server (about 650 MB, plus a little per active session) serves every session. The first turn after the agent wakes starts it, about 10 seconds; later turns skip that. It exits after 30 idle minutes (`CUGA_DAM_SERVER_IDLE`, in seconds), after it has built 32 per-session agents (`CUGA_DAM_SERVER_MAX_AGENTS`, to recycle them) or when the agent hibernates, and a change of model, settings file or install starts a fresh one. Because it serves every session, its model calls are not booked to one DAM session. Set `CUGA_DAM_SHARED=0` in the settings file to run a CUGA per turn instead. The kit cannot set memory or CPU itself; only storage.

## Updates

A Kit Update does not re-run the install. Each version's upgrade steps are in [CHANGELOG.md](CHANGELOG.md). Agents created from an earlier version of this kit, which pinned the `docker.io/vinodmut/cuga-dam` image, cannot move to this version in place: skip the update and create a new agent from the kit.

## Development

```sh
uv run ruff check . && uv run ruff format --check .
uv run pytest -m unit                      # tests that need CUGA skip
DAM_KIT_SCHEMA=<dam>/helm/starter-kits/kit.schema.json \
  PYTHONPATH=<cuga-checkout>/src <cuga-venv>/bin/python -m pytest -m unit   # all of them
```

Tests carry `@pytest.mark.unit` or `@pytest.mark.e2e`. The relay tests run CUGA's real ACP adapter with a scripted runner (`tests/fixtures/fake_cuga.py`), so they need no model. [docs/proposal-cuga-builtin-harness.md](docs/proposal-cuga-builtin-harness.md) describes how CUGA could become a DAM harness, which would remove the Pi relay.
