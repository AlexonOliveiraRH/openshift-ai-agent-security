#!/bin/bash
# Summit Connect 2026 - Cleanup Script
# Removes all demo resources from the OpenShift cluster.
#
# Usage: ./cleanup.sh

set -euo pipefail

YELLOW="\033[93m"
RED="\033[91m"
GREEN="\033[92m"
BOLD="\033[1m"
RESET="\033[0m"

echo -e "\n${RED}${BOLD}Summit Connect 2026 - Demo Cleanup${RESET}"
echo -e "${RED}${BOLD}==================================${RESET}\n"
echo -e "${YELLOW}This will delete ALL demo resources from the cluster.${RESET}"
echo -e "${YELLOW}Press Ctrl+C to cancel, or Enter to continue...${RESET}"
read -r

echo "Removing MCP Server..."
helm uninstall mcp-server -n mcp-server 2>/dev/null || true
oc delete route mcp-server -n mcp-server 2>/dev/null || true

echo "Removing monitoring resources..."
oc delete persesdashboard agent-security -n agent-demo 2>/dev/null || true
oc delete servicemonitor otel-collector-monitor -n agent-demo 2>/dev/null || true
oc delete opentelemetrycollector otel-collector -n agent-demo 2>/dev/null || true

echo "Removing Target API..."
oc delete deployment target-api-unsecured target-api-secured -n agent-demo 2>/dev/null || true
oc delete svc target-api-unsecured target-api-secured -n agent-demo 2>/dev/null || true
oc delete route target-api-unsecured target-api-secured -n agent-demo 2>/dev/null || true
oc delete configmap target-api-code -n agent-demo 2>/dev/null || true

echo "Removing LLM Server..."
oc delete deployment llm-server -n llm-serving 2>/dev/null || true
oc delete svc llm-server -n llm-serving 2>/dev/null || true
oc delete route llm-server -n llm-serving 2>/dev/null || true
oc delete pvc llm-models -n llm-serving 2>/dev/null || true
oc delete secret hf-token -n llm-serving 2>/dev/null || true

echo "Removing Keycloak..."
oc delete keycloak keycloak -n keycloak 2>/dev/null || true

echo "Removing namespaces..."
oc delete ns agent-demo llm-serving mcp-server 2>/dev/null || true
# Keep keycloak namespace if operator is installed there
echo -e "${YELLOW}Note: keycloak namespace kept (operator may be installed there).${RESET}"
echo -e "${YELLOW}To remove it: oc delete ns keycloak${RESET}"

echo -e "\n${GREEN}${BOLD}Cleanup complete.${RESET}"
