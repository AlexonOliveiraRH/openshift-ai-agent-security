#!/bin/bash
# Summit Connect 2026 - Verify All Components
# Checks that all demo components are running and accessible.

set -euo pipefail

GREEN="\033[92m"
RED="\033[91m"
YELLOW="\033[93m"
BOLD="\033[1m"
RESET="\033[0m"

PASS=0
FAIL=0

check() {
  local desc="$1"
  local cmd="$2"
  if eval "$cmd" >/dev/null 2>&1; then
    echo -e "${GREEN}  [PASS]${RESET} $desc"
    PASS=$((PASS + 1))
  else
    echo -e "${RED}  [FAIL]${RESET} $desc"
    FAIL=$((FAIL + 1))
  fi
}

echo -e "\n${BOLD}Summit Connect 2026 - Component Verification${RESET}"
echo -e "${BOLD}==============================================${RESET}\n"

CLUSTER_DOMAIN=$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}' 2>/dev/null || echo "apps.example.com")

echo -e "${BOLD}Namespaces:${RESET}"
check "keycloak namespace" "oc get ns keycloak"
check "agent-demo namespace" "oc get ns agent-demo"
check "llm-serving namespace" "oc get ns llm-serving"
check "mcp-server namespace" "oc get ns mcp-server"

echo -e "\n${BOLD}Pods (Running):${RESET}"
check "Keycloak pod" "oc get pods -n keycloak -l app=keycloak --field-selector=status.phase=Running -o name 2>/dev/null | grep -q . || oc get pods -n keycloak -l app.kubernetes.io/name=keycloak --field-selector=status.phase=Running -o name | grep -q ."
check "Target API unsecured" "oc get pods -n agent-demo -l app=target-api-unsecured --field-selector=status.phase=Running -o name | grep -q ."
check "Target API secured" "oc get pods -n agent-demo -l app=target-api-secured --field-selector=status.phase=Running -o name | grep -q ."
check "LLM server" "oc get pods -n llm-serving -l app=llm-server --field-selector=status.phase=Running -o name | grep -q ."
check "MCP server" "oc get pods -n mcp-server -o name | grep -q ."
check "OTel Collector" "oc get pods -n agent-demo -l app.kubernetes.io/name=otel-collector-collector -o name | grep -q ."

echo -e "\n${BOLD}Routes:${RESET}"
check "Keycloak route" "oc get route -n keycloak -o name | grep -q ."
check "Target API unsecured route" "oc get route target-api-unsecured -n agent-demo -o name"
check "Target API secured route" "oc get route target-api-secured -n agent-demo -o name"
check "LLM server route" "oc get route llm-server -n llm-serving -o name"
check "MCP server route" "oc get route mcp-server -n mcp-server -o name"

echo -e "\n${BOLD}Endpoints (HTTP):${RESET}"
check "Keycloak health" "curl -sk https://keycloak-keycloak.${CLUSTER_DOMAIN}/realms/master | grep -q realm"
check "Target API unsecured health" "curl -sk https://target-api-unsecured-agent-demo.${CLUSTER_DOMAIN}/health | grep -q healthy"
check "Target API secured health" "curl -sk https://target-api-secured-agent-demo.${CLUSTER_DOMAIN}/health | grep -q healthy"
check "LLM server health" "curl -sk https://llm-server-llm-serving.${CLUSTER_DOMAIN}/health | grep -q ok"

echo -e "\n${BOLD}RHBK Configuration:${RESET}"
check "Agents realm exists" "curl -sk https://keycloak-keycloak.${CLUSTER_DOMAIN}/realms/agents | grep -q agents"

echo -e "\n${BOLD}Monitoring:${RESET}"
check "OTel Collector pod" "oc get pods -n agent-demo -l app.kubernetes.io/name=otel-collector-collector -o name | grep -q ."
check "ServiceMonitor exists" "oc get servicemonitor otel-collector-monitor -n agent-demo -o name"
check "PrometheusRule exists" "oc get prometheusrule agent-security-alerts -n agent-demo -o name"
check "UIPlugin monitoring" "oc get uiplugin monitoring -o jsonpath='{.status.conditions[?(@.type==\"Available\")].status}' | grep -q True"
check "Perses server" "oc get pods -n openshift-operators -l app.kubernetes.io/name=perses --field-selector=status.phase=Running -o name | grep -q ."
check "PersesGlobalDatasource" "oc get persesglobaldatasource thanos-querier-global-datasource -o jsonpath='{.status.conditions[?(@.type==\"Available\")].status}' | grep -q True"
check "PersesDashboard available" "oc get persesdashboard agent-security -n agent-demo -o jsonpath='{.status.conditions[?(@.type==\"Available\")].status}' | grep -q True"

echo -e "\n${BOLD}============================================${RESET}"
echo -e "  ${GREEN}Passed: ${PASS}${RESET}  |  ${RED}Failed: ${FAIL}${RESET}"
echo -e "${BOLD}============================================${RESET}"

if [ "$FAIL" -gt 0 ]; then
  echo -e "\n${YELLOW}Some checks failed. Review the failed items above.${RESET}"
  echo -e "For troubleshooting, see: lab/docs/guide-troubleshooting.md"
  exit 1
else
  echo -e "\n${GREEN}${BOLD}All checks passed! Demo environment is ready.${RESET}"
fi
