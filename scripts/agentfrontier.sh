#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if command -v agentfrontier >/dev/null 2>&1; then
  exec agentfrontier "$@"
elif command -v python >/dev/null 2>&1 && python -c "import agentfrontier" >/dev/null 2>&1; then
  exec python -m agentfrontier.cli "$@"
elif command -v python3 >/dev/null 2>&1 && python3 -c "import agentfrontier" >/dev/null 2>&1; then
  exec python3 -m agentfrontier.cli "$@"
elif [[ -f "$REPO_ROOT/src/agentfrontier/cli.py" ]]; then
  exec python "$REPO_ROOT/src/agentfrontier/cli.py" "$@"
else
  echo "ERROR: AgentFrontier is not installed. Run: pip install agentfrontier" >&2
  exit 1
fi
