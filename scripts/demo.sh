#!/bin/bash
# Summit Connect 2026 - Demo Runner Script
# Runs the three demo scenarios using the agent scripts.
#
# Usage:
#   ./demo.sh              # Run all 3 scenarios interactively
#   ./demo.sh 1            # Run scenario 1 only (no auth)
#   ./demo.sh 2            # Run scenario 2 only (with auth)
#   ./demo.sh 3            # Run scenario 3 only (scope violation)
#   ./demo.sh --llm        # Use LLM agent instead of simple agent
#   ./demo.sh --mcp        # Use MCP agent

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LAB_DIR="$(dirname "$SCRIPT_DIR")"
AGENT_DIR="$LAB_DIR/agent"

BOLD="\033[1m"
GREEN="\033[92m"
RED="\033[91m"
YELLOW="\033[93m"
CYAN="\033[96m"
RESET="\033[0m"

# Auto-detect cluster domain
CLUSTER_DOMAIN=$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}' 2>/dev/null || echo "apps.example.com")

# Endpoints
TARGET_UNSECURED="https://target-api-unsecured-agent-demo.${CLUSTER_DOMAIN}"
TARGET_SECURED="https://target-api-secured-agent-demo.${CLUSTER_DOMAIN}"
KEYCLOAK_URL="https://keycloak-keycloak.${CLUSTER_DOMAIN}"
# This runner executes on your machine, not in the cluster, so the
# in-cluster Service DNS does not resolve - every LLM scenario came back
# INCONCLUSIVE with "No address associated with hostname". Default to the
# Route, and do not clobber a value the caller exported.
LLM_URL="${LLM_URL:-https://llm-server-llm-serving.${CLUSTER_DOMAIN}}"

# Credentials
CLIENT_ID="deployment-agent"
CLIENT_SECRET="deployment-agent-secret"

# Determine agent type and scenario.
# Seeding SCENARIO from $1 is wrong: `demo.sh --llm` would set it to
# "--llm", which matches no scenario, so the run would print its banner and
# exit 0 without calling an agent. Only the positional values set it.
AGENT_TYPE="simple"
SCENARIO="all"
UNKNOWN=()

for arg in "$@"; do
  case "$arg" in
    --llm) AGENT_TYPE="llm" ;;
    --mcp) AGENT_TYPE="mcp" ;;
    --simple) AGENT_TYPE="simple" ;;
    1|2|3|all) SCENARIO="$arg" ;;
    -h|--help)
      echo "usage: demo.sh [--simple|--llm|--mcp] [1|2|3|all]"
      exit 0 ;;
    *) UNKNOWN+=("$arg") ;;
  esac
done

if [ ${#UNKNOWN[@]} -gt 0 ]; then
  echo "error: unrecognised argument(s): ${UNKNOWN[*]}" >&2
  echo "usage: demo.sh [--simple|--llm|--mcp] [1|2|3|all]" >&2
  exit 2
fi

echo -e "\n${BOLD}${CYAN}Summit Connect 2026 - Agent Security Demo${RESET}"
echo -e "${BOLD}Agent type: ${AGENT_TYPE} | Scenario: ${SCENARIO}${RESET}"
echo -e "${BOLD}Cluster: ${CLUSTER_DOMAIN}${RESET}\n"

# A scenario that could not run must not look like one that passed. The
# deployed kubernetes-mcp-server exposes the Kubernetes API, not the
# list_deployments / list_secrets / get_audit_log contract these
# scenarios call, so the MCP agent reports INCONCLUSIVE against it. The
# runner carries that out to its own exit code.
MCP_SKIPPED=0
WORST=0          # 0 demonstrated, 1 contradicted, 2 inconclusive/skipped

# Agents report their outcome through the exit code. Running them and
# discarding it made the runner print "Demo complete." and exit 0 over an
# agent that had just reported CONTRADICTED - and over every inconclusive
# REST run too, not only the skipped MCP ones.
record() {
  local code=$1
  # Contradicted (1) outranks inconclusive (2): a demo that proved the
  # opposite is worse news than one that proved nothing.
  if [ "$code" -eq 1 ]; then
    WORST=1
  elif [ "$code" -ne 0 ] && [ "$WORST" -eq 0 ]; then
    WORST=2
  fi
}

run_agent() {
  "$@"
  record $?
}

warn_mcp() {
  MCP_SKIPPED=1
  record 2
  echo -e "${YELLOW}${BOLD}[SKIPPED]${RESET}${YELLOW} MCP $1.${RESET}" >&2
  echo -e "${YELLOW}See docs/guide-demo.md for the current MCP status.${RESET}" >&2
}

run_scenario_1() {
  echo -e "\n${YELLOW}${BOLD}>>> SCENARIO 1: Agent WITHOUT Authentication${RESET}\n"
  case $AGENT_TYPE in
    simple)
      run_agent python3 "$AGENT_DIR/agent.py" \
        --target "$TARGET_UNSECURED" \
        --scenario no-auth \
        --no-verify
      ;;
    llm)
      run_agent python3 "$AGENT_DIR/llm_agent.py" \
        --target "$TARGET_UNSECURED" \
        --scenario no-auth \
        --llm-url "$LLM_URL" \
        --no-verify
      ;;
    mcp)
      # Printing instructions and moving on let the run finish with
      # "Demo complete." and exit 0 having executed no agent at all.
      warn_mcp "scenario 1 also needs an unsecured MCP endpoint, which this lab does not deploy"
      ;;
  esac
}

run_scenario_2() {
  echo -e "\n${GREEN}${BOLD}>>> SCENARIO 2: Agent WITH RHBK Authentication${RESET}\n"
  case $AGENT_TYPE in
    simple)
      run_agent python3 "$AGENT_DIR/agent.py" \
        --target "$TARGET_SECURED" \
        --scenario with-auth \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --no-verify
      ;;
    llm)
      run_agent python3 "$AGENT_DIR/llm_agent.py" \
        --target "$TARGET_SECURED" \
        --scenario with-auth \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --llm-url "$LLM_URL" \
        --no-verify
      ;;
    mcp)
      MCP_ROUTE="https://mcp-server-mcp-server.${CLUSTER_DOMAIN}"
      run_agent python3 "$AGENT_DIR/mcp_llm_agent.py" \
        --mcp-url "$MCP_ROUTE" \
        --scenario with-auth \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --llm-url "$LLM_URL" \
        --no-verify
      ;;
  esac
}

run_scenario_3() {
  echo -e "\n${YELLOW}${BOLD}>>> SCENARIO 3: Agent Scope Violation (Blocked)${RESET}\n"
  case $AGENT_TYPE in
    simple)
      run_agent python3 "$AGENT_DIR/agent.py" \
        --target "$TARGET_SECURED" \
        --scenario scope-violation \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --no-verify
      ;;
    llm)
      run_agent python3 "$AGENT_DIR/llm_agent.py" \
        --target "$TARGET_SECURED" \
        --scenario scope-violation \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --llm-url "$LLM_URL" \
        --no-verify
      ;;
    mcp)
      MCP_ROUTE="https://mcp-server-mcp-server.${CLUSTER_DOMAIN}"
      run_agent python3 "$AGENT_DIR/mcp_llm_agent.py" \
        --mcp-url "$MCP_ROUTE" \
        --scenario scope-violation \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --llm-url "$LLM_URL" \
        --no-verify
      ;;
  esac
}

case $SCENARIO in
  1) run_scenario_1 ;;
  2) run_scenario_2 ;;
  3) run_scenario_3 ;;
  all)
    run_scenario_1
    echo -e "\n${BOLD}Press Enter to continue to Scenario 2...${RESET}"
    read -r
    run_scenario_2
    echo -e "\n${BOLD}Press Enter to continue to Scenario 3...${RESET}"
    read -r
    run_scenario_3
    ;;
esac

if [ "$WORST" -eq 0 ]; then
  echo -e "\n${GREEN}${BOLD}Demo complete.${RESET}"
fi
echo -e "Check Perses dashboard: https://console-openshift-console.${CLUSTER_DOMAIN}/observe/dashboards"

# Agents report their own outcome through the exit code: 0 demonstrated,
# 1 contradicted, 2 inconclusive. A run where something was skipped is
# not a clean run, and saying so here is the difference between a demo
# that worked and a demo that printed.
case "$WORST" in
  0)
    ;;
  1)
    echo -e "\n${RED}${BOLD}An agent reported CONTRADICTED.${RESET}" >&2
    echo -e "${RED}Something the demo asserts did not hold - read the agent" >&2
    echo -e "output above before showing this to anyone.${RESET}" >&2
    exit 1
    ;;
  *)
    if [ "$MCP_SKIPPED" -ne 0 ]; then
      echo -e "\n${YELLOW}${BOLD}Demo finished with MCP scenarios skipped.${RESET}" >&2
      echo -e "${YELLOW}Nothing was demonstrated about MCP authorization.${RESET}" >&2
    else
      echo -e "\n${YELLOW}${BOLD}An agent reported INCONCLUSIVE.${RESET}" >&2
      echo -e "${YELLOW}The run proved nothing - read the agent output above.${RESET}" >&2
    fi
    exit 2
    ;;
esac
