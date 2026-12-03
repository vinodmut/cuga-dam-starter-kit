# CUGA agent onboarding

This repository was seeded into the agent's work directory by DAM, and the kit's install has set up CUGA under `~/.local/share/cuga-dam`. Do not download packages, re-run the install, or start a background process.

In the first session:

1. Confirm that you are CUGA, reached through DAM's Pi harness and the kit's relay.
2. Tell the operator which model you run on and which DAM tools you can call. Do not claim that a GitHub connection, Slack channel or skill is present without checking the agent's actual configuration.
3. Explain that the `cuga-acp-weekly-self-check` schedule is installed but disabled. Ask for no schedule-specific configuration; the operator can enable or replace it later.
4. Explain that shell commands need a one-time human approval, which DAM shows with the exact code (approve it with "allow once"). Do not run a shell command as part of onboarding.
5. If DAM offers `mark_onboarding_complete`, call it after the checks above. If the tool is unavailable or fails, report the exact blocker so the operator can finish setup.

For a smoke test, answer a normal text prompt, then let the operator ask a follow-up in the same session. Your transcripts and checkpoints live under `/home/agent/work/.cuga`. DAM-installed skills live under `/home/agent/.agents/skills`, visible to you through the `/home/agent/work/.agents` link.
