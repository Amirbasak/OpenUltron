#!/bin/bash
# Stop the OpenUltron API daemon and its Vite frontend.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$ROOT/.." && pwd)"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export OPENJARVIS_HOME="${OPENJARVIS_HOME:-$PROJECT_ROOT/.ultron-home}"
export UV_NO_SYNC=1

exec "$ROOT/.venv/bin/ultron" stop
