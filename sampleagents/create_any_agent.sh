#!/usr/bin/env bash
set -euo pipefail

echo "======================================================================"
echo "  AgentFrontier: Generalized Multi-Domain Agent Builder (Linux/macOS)"
echo "======================================================================"
echo ""

AF_CMD=""
if command -v agentfrontier >/dev/null 2>&1; then
  AF_CMD="agentfrontier"
elif command -v python >/dev/null 2>&1 && python -c "import agentfrontier" >/dev/null 2>&1; then
  AF_CMD="python -m agentfrontier.cli"
elif command -v python3 >/dev/null 2>&1 && python3 -c "import agentfrontier" >/dev/null 2>&1; then
  AF_CMD="python3 -m agentfrontier.cli"
else
  echo "ERROR: AgentFrontier is not installed in your current Python environment."
  echo ""
  echo "Install AgentFrontier using one of the following commands and re-run this script:"
  echo "  pip install -e . --no-build-isolation"
  echo "  pip install -e \".[postgres]\""
  exit 1
fi

exec $AF_CMD wizard
