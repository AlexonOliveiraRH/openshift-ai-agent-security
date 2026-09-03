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

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LAB_DIR="$(dirname "$SCRIPT_DIR")"
AGENT_DIR="$LAB_DIR/agent"

BOLD="\033[1m"
GREEN="\033[92m"
YELLOW="\033[93m"
CYAN="\033[96m"
RESET="\033[0m"

# Auto-detect cluster domain
CLUSTER_DOMAIN=$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}' 2>/dev/null || echo "apps.example.alolivei.tamlab.rdu2.redhat.com")

# Endpoints
TARGET_UNSECURED="https://target-api-unsecured-agent-demo.${CLUSTER_DOMAIN}"
TARGET_SECURED="https://target-api-secured-agent-demo.${CLUSTER_DOMAIN}"
KEYCLOAK_URL="https://keycloak-keycloak.${CLUSTER_DOMAIN}"
LLM_URL="http://llm-server.llm-serving.svc.cluster.local:8080"

# Credentials
CLIENT_ID="deployment-agent"
CLIENT_SECRET="deployment-agent-secret"

# Determine agent type
AGENT_TYPE="simple"
SCENARIO="${1:-all}"

for arg in "$@"; do
  case "$arg" in
    --llm) AGENT_TYPE="llm"; shift ;;
    --mcp) AGENT_TYPE="mcp"; shift ;;
    1|2|3|all) SCENARIO="$arg" ;;
  esac
done

echo -e "\n${BOLD}${CYAN}Summit Connect 2026 - Agent Security Demo${RESET}"
echo -e "${BOLD}Agent type: ${AGENT_TYPE} | Scenario: ${SCENARIO}${RESET}"
echo -e "${BOLD}Cluster: ${CLUSTER_DOMAIN}${RESET}\n"

run_scenario_1() {
  echo -e "\n${YELLOW}${BOLD}>>> SCENARIO 1: Agent WITHOUT Authentication${RESET}\n"
  case $AGENT_TYPE in
    simple)
      python3 "$AGENT_DIR/agent.py" \
        --target "$TARGET_UNSECURED" \
        --scenario no-auth \
        --no-verify
      ;;
    llm)
      python3 "$AGENT_DIR/llm_agent.py" \
        --target "$TARGET_UNSECURED" \
        --scenario no-auth \
        --llm-url "$LLM_URL" \
        --no-verify
      ;;
    mcp)
      echo "MCP scenario 1 requires an unsecured MCP server endpoint."
      echo "Run manually: python3 $AGENT_DIR/mcp_llm_agent.py --mcp-url <URL> --scenario no-auth --no-verify"
      ;;
  esac
}

run_scenario_2() {
  echo -e "\n${GREEN}${BOLD}>>> SCENARIO 2: Agent WITH RHBK Authentication${RESET}\n"
  case $AGENT_TYPE in
    simple)
      python3 "$AGENT_DIR/agent.py" \
        --target "$TARGET_SECURED" \
        --scenario with-auth \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --no-verify
      ;;
    llm)
      python3 "$AGENT_DIR/llm_agent.py" \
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
      python3 "$AGENT_DIR/mcp_llm_agent.py" \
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
      python3 "$AGENT_DIR/agent.py" \
        --target "$TARGET_SECURED" \
        --scenario scope-violation \
        --keycloak-url "$KEYCLOAK_URL" \
        --client-id "$CLIENT_ID" \
        --client-secret "$CLIENT_SECRET" \
        --no-verify
      ;;
    llm)
      python3 "$AGENT_DIR/llm_agent.py" \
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
      python3 "$AGENT_DIR/mcp_llm_agent.py" \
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

echo -e "\n${GREEN}${BOLD}Demo complete.${RESET}"
echo -e "Check Perses dashboard: https://console-openshift-console.${CLUSTER_DOMAIN}/observe/dashboards"
