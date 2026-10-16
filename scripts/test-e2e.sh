#!/bin/bash
# Run from an authenticated OpenShift session with the documented prerequisites.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bash "$SCRIPT_DIR/verify.sh"
bash "$SCRIPT_DIR/demo.sh" --simple all --non-interactive
bash "$SCRIPT_DIR/demo.sh" --llm all --non-interactive
bash "$SCRIPT_DIR/demo.sh" --mcp all --non-interactive
python3 "$SCRIPT_DIR/verify_metrics.py" --transport all
echo "PASS: resource checks, nine scenarios, and REST/MCP counter growth."
