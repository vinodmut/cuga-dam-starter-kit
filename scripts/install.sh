#!/bin/bash
# Install CUGA and the kit's DAM integration into the agent's home.
#
# DAM runs this once when it creates an agent from the kit (as root, in ~/work,
# with a 15-minute limit). A Kit Update does not re-run it; the CHANGELOG's
# upgrade steps do. It is idempotent, so running it again is safe.
#
# Everything lands under the home, which survives restarts and image updates:
#   ~/.local/share/cuga-dam/{python,src,venv,fastembed,lib,bin,settings.dam.toml}
#   ~/.pi/agent/extensions/cuga-relay   (the Pi extension that relays to CUGA)
#   ~/.local/share/aube/bin             (wrappers on the harness PATH)
set -euo pipefail

# CUGA with the ACP hooks this kit needs (vinodmut/cuga-agent, branch feat/dam-acp-hooks).
CUGA_REPO="${CUGA_REPO:-https://github.com/vinodmut/cuga-agent.git}"
CUGA_COMMIT="${CUGA_COMMIT:-69fd8a1f3d250c89b9ce7761feea64b900f054ef}"
EMBEDDING_MODEL="BAAI/bge-small-en-v1.5"

KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${CUGA_DAM_ROOT:-$HOME/.local/share/cuga-dam}"
PATH_BIN="$HOME/.local/share/aube/bin"
PI_EXTENSIONS="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/extensions"
export UV_CACHE_DIR="$HOME/.cache/uv" UV_LINK_MODE=copy UV_PYTHON_INSTALL_DIR="$ROOT/python"
mkdir -p "$ROOT" "$PATH_BIN" "$PI_EXTENSIONS"

started=$(date +%s)
step() { echo "cuga-dam install: $1 ($(($(date +%s) - started))s)"; }
command -v uv >/dev/null || { echo "cuga-dam install: uv is not on PATH ($PATH)" >&2; exit 1; }

# 1. A Python of the home's own, so the venv survives base-image changes.
uv python install 3.12 >/dev/null
step "python 3.12 ready"

# 2. CUGA's source at the pinned commit (only what uv needs to build it).
src="$ROOT/src"
mkdir -p "$src"
if [ "$(git -C "$src" rev-parse HEAD 2>/dev/null || true)" != "$CUGA_COMMIT" ]; then
  git -C "$src" init -q
  git -C "$src" remote remove origin 2>/dev/null || true
  git -C "$src" remote add origin "$CUGA_REPO"
  git -C "$src" sparse-checkout set --no-cone /pyproject.toml /uv.lock /README.md /LICENSE /NOTICE '/src/'
  git -C "$src" fetch -q --depth 1 --filter=blob:none origin "$CUGA_COMMIT"
  git -C "$src" checkout -q --force FETCH_HEAD
fi
step "CUGA ${CUGA_COMMIT:0:9} fetched"

# 3. CUGA's locked dependencies with its ACP extra, minus the document, vision and
# GPU stacks this text agent never loads (the same list the old image excluded).
# CUGA keeps one version number across commits, so always rebuild it from the
# pinned source; otherwise a re-run after a commit bump keeps the old code.
sync_args=(--reinstall-package cuga)
while read -r package; do
  [ -n "$package" ] && sync_args+=(--no-install-package "$package")
done < "$KIT/scripts/cuga-exclusions.txt"
(cd "$src" && UV_PROJECT_ENVIRONMENT="$ROOT/venv" uv sync --frozen --no-dev --no-editable --extra acp \
  --python 3.12 --python-preference only-managed "${sync_args[@]}" >/dev/null)
step "CUGA installed"

# 4. The kit's DAM integration, settings, launchers and Pi extension.
rm -rf "$ROOT/lib.new" && mkdir -p "$ROOT/lib.new" "$ROOT/bin"
cp -R "$KIT/src/cuga_dam" "$ROOT/lib.new/"
find "$ROOT/lib.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$ROOT/lib" && mv "$ROOT/lib.new" "$ROOT/lib"
cp "$KIT/config/settings.dam.toml" "$ROOT/settings.dam.toml"
for tool in cuga-dam-acp cuga-dam-relay cuga-chat cuga-python; do
  install -m 0755 "$KIT/scripts/$tool" "$ROOT/bin/$tool"
  ln -sfn "$ROOT/bin/$tool" "$PATH_BIN/$tool"
done
rm -rf "$PI_EXTENSIONS/cuga-relay.new"
cp -R "$KIT/pi/extensions/cuga-relay" "$PI_EXTENSIONS/cuga-relay.new"
rm -rf "$PI_EXTENSIONS/cuga-relay" && mv "$PI_EXTENSIONS/cuga-relay.new" "$PI_EXTENSIONS/cuga-relay"
step "integration and Pi extension installed"

# 5. CUGA's policy embedding model, so no turn needs Hugging Face.
HF_HUB_OFFLINE=0 "$ROOT/venv/bin/python" -c \
  "from fastembed import TextEmbedding; list(TextEmbedding('$EMBEDDING_MODEL', cache_dir='$ROOT/fastembed').embed(['ready']))" \
  >/dev/null
step "embedding model cached"

# 6. The owner's settings file, created once and never overwritten.
owner_env="$HOME/.config/cuga-dam/env"
if [ ! -e "$owner_env" ]; then
  mkdir -p "$(dirname "$owner_env")"
  cat > "$owner_env" <<'EOF'
# Settings for CUGA on DAM, read each time CUGA starts. The kit's install never
# overwrites this file. Uncomment a line to use it.
#
# Pin CUGA to one model instead of the one DAM's chat picker chooses:
# CUGA_DAM_MODEL=cb/rits/deepseek-ai/DeepSeek-V4.1-Flash-1017
#
# Turn on the github_create_issue tool for one repository (each issue needs approval):
# CUGA_DAM_GITHUB_REPOSITORY=owner/repo
# CUGA_DAM_GITHUB_API_URL=https://api.github.com
EOF
fi

# 7. Start CUGA's ACP server once and open a session, with no model call.
"$ROOT/bin/cuga-dam-relay" check
uv cache prune --ci >/dev/null 2>&1 || true
kit_commit="$(git -C "$KIT" rev-parse HEAD 2>/dev/null || echo unknown)"
printf '{"cugaRepo": "%s", "cugaCommit": "%s", "kitCommit": "%s", "installedAt": "%s"}\n' \
  "$CUGA_REPO" "$CUGA_COMMIT" "$kit_commit" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$ROOT/installed.json"
step "done"
