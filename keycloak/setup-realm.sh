#!/bin/bash
# Compatibility entry point for the RHBK realm role.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$SCRIPT_DIR/../scripts/setup-realm.sh" "$@"
