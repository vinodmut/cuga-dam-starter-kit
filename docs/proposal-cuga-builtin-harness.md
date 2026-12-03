# Proposal: CUGA as a DAM built-in harness

Status: draft for the DAM team, not filed.

## Problem

DAM starts every chat, Slack and schedule turn through `/usr/local/bin/harness-chat`, which on the default image runs one of the built-in harnesses (`claude-code`, `codex`, `pi`, `bob`, `copilot`, `hermes`). A starter kit cannot add a harness without an image of its own, and DAM recommends kits that add code to the base image instead of shipping images.

This kit therefore relays: Pi takes each turn, a Pi extension registers CUGA as a model, and a relay hands the turn to CUGA's ACP server. It works, but it:

- depends on Pi, pi-acp and DAM's `pi-acp-patch.mjs` internals (the model swap, a custom provider stream, confirm dialogs raised from a captured context);
- starts a CUGA process per Pi process, so every Slack or schedule turn pays CUGA's start-up (about 10 seconds) and memory (about 650 MB);
- keeps two transcripts (Pi's and CUGA's) and maps one to the other;
- needs approvals answered with "allow once", because they arrive as Pi confirm dialogs.

CUGA already speaks ACP (`cuga-acp`), so it can be a harness the way Hermes is.

## Proposed change, mirroring `packages/agents/hermes/`

| File | Content |
| --- | --- |
| `packages/agents/cuga/image.toml` | `[tools."pipx:cuga"]` with `extras = "acp"` and a pinned version, plus the DAM glue (this kit's `src/cuga_dam`) as a package; `[oci.env] PLATFORM_HARNESS = "cuga"`, `HF_HUB_OFFLINE = "1"`, `FASTEMBED_CACHE_PATH`, and the embedding model baked in |
| `packages/agents/cuga/rootfs/usr/local/bin/harness-chat` | `exec cuga-platform acp` |
| `packages/agents/cuga/rootfs/usr/local/bin/harness-terminal` | `exec cuga-platform terminal` |
| `packages/agents/cuga/rootfs/usr/local/bin/cuga-platform` | writes CUGA's model settings from the router env (`PLATFORM_MODEL_ROUTER_URL`, the `platform:conn:router` key, `X-Platform-Harness: cuga`), then execs this kit's `cuga-dam-acp` logic |
| `packages/agents/cuga/rootfs/app/runtime-manifest.yaml` | `modelRouter: { dialects: [openai-chat], sessionModel: { configOption: model }, defaultModelEnv: [PLATFORM_MODEL] }`; `initializeCapabilities` with `loadSession: true`, `sessionCapabilities.list`, MCP `http`/`sse`; an `mcp-entry` driver writing the session's MCP servers where CUGA reads them |

Name registrations that every harness needs:

- `harnessFamilySchema` (`packages/api-server-api/src/modules/templates/schemas.ts`) and the feature schemas (`packages/api-server-api/src/modules/features/schemas.ts`, `modes.ts`; likely behind a feature flag, as Hermes is)
- the `harnesses` and `image.harness` enums in `helm/starter-kits/kit.schema.json`
- helm values and validators, preferred models, the UI's harness icons, and the image build's harness list
- the harness initialize-capabilities test

## Open questions for the DAM team

1. **Image size.** CUGA adds about 800 MB to the shared default image, even without its document and vision stacks. A slimmer CUGA extra upstream, or a separate CUGA template, would avoid that cost for agents that never use it.
2. **Model selection.** CUGA reads its model from `MODEL_NAME` when it starts. As a harness it should accept the session's model through `session/set_config_option` (a CUGA change).
3. **Approvals.** CUGA asks for permission with ACP `session/request_permission` and allow-once and reject-once options. That already fits DAM's approvals; no Pi dialog is involved.
4. **Lifetime.** With a harness, DAM's runtime decides when CUGA's process starts and stops, and CUGA's `session/load` continues a conversation across processes, as this kit already does.

## What this kit keeps until then

The relay kit stays the supported way to run CUGA on DAM. Its unit tests and the live check in the README guard the Pi integration on every Pi or pi-acp upgrade. If CUGA becomes a harness, the kit can drop `pi/`, `relay.py` and the session map, and declare `harnesses: [cuga]`.
