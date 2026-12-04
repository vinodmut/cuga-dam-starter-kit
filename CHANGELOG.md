# Changelog

DAM's Kit Update session shows these entries for the versions it crosses and runs each version's **Upgrade** block. A Kit Update never re-runs `install.command` by itself.

## 0.2.0 — CUGA on DAM's base image

- The kit no longer pins an image. The agent runs DAM's default template on the Pi harness; the kit's Pi extension relays every turn to CUGA, installed by `scripts/install.sh` into `~/.local/share/cuga-dam`.
- CUGA comes from `vinodmut/cuga-agent`, branch `feat/dam-acp-hooks` (CUGA v0.4.5 plus the ACP hooks the integration needs), pinned in `install.sh`. The DAM integration (`cuga_dam`) now lives in this repository.
- CUGA reaches models through DAM's model router with the router's placeholder key, so the kit no longer turns off `requireConnectionAddress` or sets per-role model and URL variables.
- The `github_create_issue` tool is opt-in (`CUGA_DAM_GITHUB_REPOSITORY` in `~/.config/cuga-dam/env`) and its host is configurable (`CUGA_DAM_GITHUB_API_URL`, default github.com).
- Dropped `resources.cpu`, `resources.memory` and `hibernationTimeoutMin`, which DAM's kit schema does not read; the kit now asks for 10Gi of storage.
- CUGA's first session gets the kit's `ONBOARDING.md`, the checkout's commit and its model attached to DAM's briefing, because CUGA's file tools cannot see the checkout; onboarding then finishes with `mark_onboarding_complete` and no shell command.
- `cuga-dam-acp --print-env` shows every `CUGA_*` and `DYNACONF_*` setting CUGA would start with, so setup scripts can check them.
- The wrappers (`cuga-python`, `cuga-dam-relay`, `cuga-chat`, `cuga-dam-acp`) find the install from their own path, not `$HOME`, so they also work from CUGA's shell, which sets `HOME` to the conversation workspace.
- One warm CUGA server per agent (`cuga_dam.server`, started by the first relay that needs it) serves every session, so a Slack or schedule turn no longer pays CUGA's start-up; `CUGA_DAM_SHARED=0` restores a CUGA per turn.

### Upgrade

An agent created from 0.1.x runs the `docker.io/vinodmut/cuga-dam` image, and a Kit Update cannot change an agent's image. Do not apply this update to such an agent: skip it (`dam kit skip <agent>`) and create a new agent from the kit.

For an agent already on 0.2.x, re-run the install from the updated checkout:

```sh
cd ~/work && bash scripts/install.sh
```

## 0.1.x — custom image

The kit pinned `docker.io/vinodmut/cuga-dam`, an image with CUGA and its DAM launcher. See this repository's history before 0.2.0.
