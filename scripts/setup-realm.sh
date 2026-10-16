#!/bin/bash
# Configure the existing RHBK realm using the shared Ansible role.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec ansible-playbook "$SCRIPT_DIR/../ansible/deploy.yml" \
  -i "$SCRIPT_DIR/../ansible/inventory/hosts.yml" --tags keycloak_realm "$@"
