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

CLUSTER_DOMAIN="${CLUSTER_DOMAIN:-$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}')}"
[ -n "$CLUSTER_DOMAIN" ] || { echo "Cannot determine cluster domain" >&2; exit 1; }

echo -e "${BOLD}Namespaces:${RESET}"
check "keycloak namespace" "oc get ns keycloak"
check "agent-demo namespace" "oc get ns agent-demo"
check "llm-serving namespace" "oc get ns llm-serving"

# A pod in phase Running is not necessarily serving: a failing readiness
# probe keeps it Running while it is removed from the Service endpoints.
# Require the Ready condition, which is what a caller actually depends on.
pods_ready() {
  local ns="$1" sel="$2"
  local args=(--field-selector=status.phase=Running)
  # An empty namespace searches all of them.
  if [ -n "$ns" ]; then args+=(-n "$ns"); else args+=(-A); fi
  [ -n "$sel" ] && args+=(-l "$sel")
  oc get pods "${args[@]}" \
    -o jsonpath='{range .items[*]}{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' \
    2>/dev/null | grep -q '^True$'
}

echo -e "\n${BOLD}Pods (Ready):${RESET}"
check "Keycloak pod" "pods_ready keycloak app=keycloak || pods_ready keycloak app.kubernetes.io/name=keycloak"
check "Target API unsecured" "pods_ready agent-demo app=target-api-unsecured"
check "Target API secured" "pods_ready agent-demo app=target-api-secured"
check "LLM server" "pods_ready llm-serving app=llm-server"
check "OTel Collector" "pods_ready agent-demo app.kubernetes.io/name=otel-collector-collector"

echo -e "\n${BOLD}Routes:${RESET}"
check "Keycloak route" "oc get route -n keycloak -o name | grep -q ."
check "Target API unsecured route" "oc get route target-api-unsecured -n agent-demo -o name"
check "Target API secured route" "oc get route target-api-secured -n agent-demo -o name"
check "LLM server route" "oc get route llm-server -n llm-serving -o name"

echo -e "\n${BOLD}Endpoints (HTTP):${RESET}"
check "Keycloak health" "curl -sk https://keycloak-keycloak.${CLUSTER_DOMAIN}/realms/master | grep -q realm"
check "Target API unsecured health" "curl -sk https://target-api-unsecured-agent-demo.${CLUSTER_DOMAIN}/health | grep -q healthy"
check "Target API secured health" "curl -sk https://target-api-secured-agent-demo.${CLUSTER_DOMAIN}/health | grep -q healthy"
check "LLM server health" "curl -sk https://llm-server-llm-serving.${CLUSTER_DOMAIN}/health | grep -q ok"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
check "MCP protected endpoint" "python3 \"$SCRIPT_DIR/verify-mcp.py\" --target https://target-api-secured-agent-demo.${CLUSTER_DOMAIN} --keycloak-url https://keycloak-keycloak.${CLUSTER_DOMAIN} --no-verify"
check "MCP unprotected endpoint" "python3 \"$SCRIPT_DIR/verify-mcp.py\" --target https://target-api-unsecured-agent-demo.${CLUSTER_DOMAIN} --unsecured --no-verify"

echo -e "\n${BOLD}RHBK Configuration:${RESET}"
check "Configured realm exists" "curl -fsk https://keycloak-keycloak.${CLUSTER_DOMAIN}/realms/${KEYCLOAK_REALM:-agents} | python3 -c 'import json,sys; assert json.load(sys.stdin).get(\"realm\")'"

echo -e "\n${BOLD}Monitoring:${RESET}"
check "OTel Collector pod" "pods_ready agent-demo app.kubernetes.io/name=otel-collector-collector"
check "ServiceMonitor exists" "oc get servicemonitor otel-collector-monitor -n agent-demo -o name"
check "PrometheusRule exists" "oc get prometheusrule agent-security-alerts -n agent-demo -o name"
check "UIPlugin monitoring" "oc get uiplugin monitoring -o jsonpath='{.status.conditions[?(@.type==\"Available\")].status}' | grep -q True"
# COO runs Perses in its own install namespace; do not assume one.
check "Perses server" "pods_ready '' app.kubernetes.io/name=perses,app.kubernetes.io/managed-by=perses-operator"
check "PersesGlobalDatasource" "oc get persesglobaldatasource thanos-querier-global-datasource -o jsonpath='{.status.conditions[?(@.type==\"Available\")].status}' | grep -q True"
check "PersesDashboard available" "oc get persesdashboard agent-security -n agent-demo -o jsonpath='{.status.conditions[?(@.type==\"Available\")].status}' | grep -q True"

echo -e "\n${BOLD}============================================${RESET}"
echo -e "  ${GREEN}Passed: ${PASS}${RESET}  |  ${RED}Failed: ${FAIL}${RESET}"
echo -e "${BOLD}============================================${RESET}"

if [ "$FAIL" -gt 0 ]; then
  echo -e "\n${YELLOW}Some checks failed. Review the failed items above.${RESET}"
  echo -e "For troubleshooting, see: docs/guide-troubleshooting.md"
  exit 1
else
  echo -e "\n${GREEN}${BOLD}All resource checks passed.${RESET}"
  echo -e "The components are deployed and their endpoints answer. That is"
  echo -e "not the same as a working demo: none of these checks looks at"
  echo -e "traffic. To establish that, from the repository root:"
  echo -e "\n    python3 scripts/verify_metrics.py"
  echo -e "    bash scripts/demo.sh --simple all\n"
fi
