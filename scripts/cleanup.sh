#!/bin/bash
# Remove only resources eligible under the Ansible ownership policy.
set -euo pipefail

YELLOW="\033[93m"
RED="\033[91m"
GREEN="\033[92m"
BOLD="\033[1m"
RESET="\033[0m"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANSIBLE_DIR="$SCRIPT_DIR/../ansible"

echo -e "\n${RED}${BOLD}Summit Connect 2026 - Demo Cleanup${RESET}"
echo -e "${RED}${BOLD}==================================${RESET}\n"

if ! command -v ansible-playbook >/dev/null 2>&1; then
  echo -e "${RED}${BOLD}[ERROR]${RESET} ansible-playbook not found." >&2
  echo >&2
  echo "Cleanup runs through Ansible so that the ownership checks exist in" >&2
  echo "one place only. Install it and retry:" >&2
  echo >&2
  echo "    pip install ansible kubernetes" >&2
  echo "    ansible-galaxy collection install -r ansible/requirements.yml" >&2
  echo >&2
  echo "If you would rather remove things by hand, inspect first and delete" >&2
  echo "only what carries the lab's label:" >&2
  echo >&2
  echo "    oc get all,pvc,secret,route -A -l app.kubernetes.io/created-by=agent-security-demo" >&2
  exit 1
fi

echo -e "${YELLOW}This removes the demo resources this lab created.${RESET}"
echo -e "${YELLOW}Objects and namespaces that were already on the cluster are${RESET}"
echo -e "${YELLOW}left untouched and reported at the end of the run.${RESET}"
echo -e "${YELLOW}Press Ctrl+C to cancel, or Enter to continue...${RESET}"
read -r

cd "$ANSIBLE_DIR"
ansible-playbook cleanup.yml -i inventory/hosts.yml "$@"

echo -e "\n${GREEN}${BOLD}Cleanup complete.${RESET}"
