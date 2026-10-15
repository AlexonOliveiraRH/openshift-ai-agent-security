#!/bin/bash
# Summit Connect 2026 - Cleanup
#
# This is a wrapper. The cleanup policy lives in ansible/cleanup.yml and is
# not duplicated here.
#
# The reason is the policy itself. Removing the demo means deleting
# namespaces and objects whose names - agent-demo, llm-models, hf-token,
# target-api-secured - are ordinary enough that another workload on the
# same cluster may already use them. Deciding what the lab owns requires
# reading each object's labels and, for the shared cluster monitoring
# config, its contents. A second implementation of that logic in Bash would
# be a second thing to keep correct, and the one that drifts is the one
# that deletes something it should not have.
#
# Usage: ./cleanup.sh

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
ansible-playbook cleanup.yml "$@"

echo -e "\n${GREEN}${BOLD}Cleanup complete.${RESET}"
