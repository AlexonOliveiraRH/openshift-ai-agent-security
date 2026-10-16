#!/bin/bash
# Deploy the lab using its shared Ansible roles and ownership checks.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec ansible-playbook "$SCRIPT_DIR/../ansible/deploy.yml" \
  -i "$SCRIPT_DIR/../ansible/inventory/hosts.yml" "$@"
