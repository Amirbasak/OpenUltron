#!/bin/bash
# Launch OpenUltron (API + browser HUD) from this source checkout.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$ROOT/.." && pwd)"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export OPENJARVIS_HOME="${OPENJARVIS_HOME:-$PROJECT_ROOT/.ultron-home}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$ROOT/.uv-cache}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$ROOT/.uv-python}"
export UV_NO_SYNC=1

mkdir -p "$OPENJARVIS_HOME"

# Make sure the local Ollama daemon is reachable (used as the offline brain).
if ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    if command -v ollama >/dev/null 2>&1; then
        nohup ollama serve >"$OPENJARVIS_HOME/ollama.log" 2>&1 &
        sleep 2
    fi
fi

cd "$ROOT"
exec "$ROOT/.venv/bin/ultron" gui "$@"
