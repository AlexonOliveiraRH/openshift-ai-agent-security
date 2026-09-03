#!/bin/bash
# Summit Connect 2026 - Full Lab Setup Script
# Deploys the complete agent security demo stack on OpenShift 4.22
#
# Prerequisites:
#   - oc CLI logged into the cluster
#   - helm CLI installed
#   - HF_TOKEN environment variable set (HuggingFace token for model download)
#   - RHBK Operator installed from OperatorHub
#   - Red Hat build of OpenTelemetry operator installed
#   - Cluster Observability Operator (COO) installed
#
# Usage: ./setup-all.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LAB_DIR="$(dirname "$SCRIPT_DIR")"
MANIFESTS_DIR="$LAB_DIR/manifests"

GREEN="\033[92m"
YELLOW="\033[93m"
RED="\033[91m"
BOLD="\033[1m"
RESET="\033[0m"

log() { echo -e "${GREEN}${BOLD}[SETUP]${RESET}${GREEN} $1${RESET}"; }
warn() { echo -e "${YELLOW}${BOLD}[WARN]${RESET}${YELLOW} $1${RESET}"; }
err() { echo -e "${RED}${BOLD}[ERROR]${RESET}${RED} $1${RESET}"; exit 1; }

echo -e "\n${BOLD}Summit Connect 2026 - Agent Security Demo Setup${RESET}"
echo -e "${BOLD}================================================${RESET}\n"

# Verify prerequisites
command -v oc >/dev/null 2>&1 || err "oc CLI not found"
command -v helm >/dev/null 2>&1 || err "helm CLI not found"
oc whoami >/dev/null 2>&1 || err "Not logged into OpenShift cluster"

CLUSTER_DOMAIN=$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}')
log "Cluster domain: $CLUSTER_DOMAIN"

# Step 1: Create namespaces
log "Step 1/7: Creating namespaces..."
oc apply -f "$MANIFESTS_DIR/01-namespaces.yaml"

# Step 2: Deploy Keycloak
log "Step 2/7: Deploying Red Hat build of Keycloak..."
oc apply -f "$MANIFESTS_DIR/02-keycloak.yaml"
log "Waiting for Keycloak pod to be ready (this may take 2-3 minutes)..."
oc wait --for=condition=Ready pod -l app=keycloak -n keycloak --timeout=300s 2>/dev/null || \
  oc wait --for=condition=Ready pod -l app.kubernetes.io/name=keycloak -n keycloak --timeout=300s 2>/dev/null || \
  warn "Keycloak pod readiness check timed out - check manually with: oc get pods -n keycloak"

# Step 3: Configure Keycloak realm
log "Step 3/7: Configuring Keycloak realm and clients..."
KEYCLOAK_ROUTE=$(oc get route keycloak -n keycloak -o jsonpath='{.spec.host}' 2>/dev/null || echo "")
if [ -z "$KEYCLOAK_ROUTE" ]; then
  warn "Keycloak route not found. The operator creates it automatically."
  warn "Check with: oc get routes -n keycloak"
  KEYCLOAK_ROUTE="keycloak-keycloak.$CLUSTER_DOMAIN"
fi
KEYCLOAK_URL="https://$KEYCLOAK_ROUTE"

ADMIN_PASS=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' 2>/dev/null | base64 -d || echo "")
ADMIN_USER=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.username}' 2>/dev/null | base64 -d || echo "temp-admin")

if [ -n "$ADMIN_PASS" ]; then
  log "Found Keycloak admin credentials from secret"
  KEYCLOAK_URL="$KEYCLOAK_URL" ADMIN_USER="$ADMIN_USER" ADMIN_PASS="$ADMIN_PASS" \
    bash "$SCRIPT_DIR/setup-realm.sh"
else
  warn "Could not find Keycloak admin secret. Run setup-realm.sh manually after Keycloak is ready."
fi

# Step 4: Deploy Target API
log "Step 4/7: Deploying Target API (secured + unsecured)..."
oc apply -f "$MANIFESTS_DIR/03-target-api.yaml"
oc wait --for=condition=Available deployment/target-api-unsecured -n agent-demo --timeout=120s
oc wait --for=condition=Available deployment/target-api-secured -n agent-demo --timeout=120s

# Step 5: Deploy LLM Server
log "Step 5/7: Deploying LLM Server (llama.cpp + Granite 4.2 3B)..."
if [ -z "${HF_TOKEN:-}" ]; then
  warn "HF_TOKEN not set. Creating placeholder secret."
  warn "Set HF_TOKEN and recreate: oc create secret generic hf-token -n llm-serving --from-literal=token=\$HF_TOKEN"
  oc create secret generic hf-token -n llm-serving --from-literal=token=placeholder --dry-run=client -o yaml | oc apply -f -
else
  oc create secret generic hf-token -n llm-serving --from-literal=token="$HF_TOKEN" --dry-run=client -o yaml | oc apply -f -
fi
oc apply -f "$MANIFESTS_DIR/04-llm-server.yaml"
log "LLM model download may take 3-5 minutes. Check progress with:"
log "  oc logs -f deployment/llm-server -c download-model -n llm-serving"

# Step 6: Deploy MCP Server
log "Step 6/7: Deploying Red Hat Kubernetes MCP Server..."
helm install mcp-server oci://quay.io/redhat-ai-services/kubernetes-mcp-server-chart \
  -n mcp-server -f "$MANIFESTS_DIR/05-mcp-server-values.yaml" 2>/dev/null || \
  helm upgrade mcp-server oci://quay.io/redhat-ai-services/kubernetes-mcp-server-chart \
  -n mcp-server -f "$MANIFESTS_DIR/05-mcp-server-values.yaml"

MCP_SVC=$(oc get svc -n mcp-server -l app.kubernetes.io/name=kubernetes-mcp-server -o name 2>/dev/null | head -1)
if [ -n "$MCP_SVC" ]; then
  MCP_SVC_NAME=$(basename "$MCP_SVC")
  oc create route edge mcp-server --service="$MCP_SVC_NAME" --port=8080 -n mcp-server 2>/dev/null || true
fi

# Step 7: Deploy Monitoring
log "Step 7/7: Deploying monitoring stack (OTel + Alerting + Perses Dashboard)..."
# Enable user workload monitoring
oc apply -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: cluster-monitoring-config
  namespace: openshift-monitoring
data:
  config.yaml: |
    enableUserWorkload: true
EOF
# Apply namespace-scoped resources (OTel, ServiceMonitor, PrometheusRule, PersesDashboard)
cat "$MANIFESTS_DIR/06-monitoring.yaml" | oc apply -f -
oc wait --for=condition=Available deployment -l app.kubernetes.io/name=otel-collector-collector -n agent-demo --timeout=120s 2>/dev/null || \
  warn "OTel Collector readiness timed out - check: oc get pods -n agent-demo"
# Wait for Perses server (created by COO in openshift-operators)
oc wait --for=condition=Ready pod -l app.kubernetes.io/name=perses -n openshift-operators --timeout=120s 2>/dev/null || \
  warn "Perses server readiness timed out - check: oc get pods -n openshift-operators -l app.kubernetes.io/name=perses"
log "Monitoring deployed: OTel Collector + ServiceMonitor + PrometheusRule + Perses Dashboard"

echo -e "\n${GREEN}${BOLD}============================================${RESET}"
echo -e "${GREEN}${BOLD}  Setup Complete!${RESET}"
echo -e "${GREEN}${BOLD}============================================${RESET}"
echo ""
echo "Routes:"
echo "  Keycloak:           https://$KEYCLOAK_ROUTE"
oc get route -n agent-demo -o custom-columns='NAME:.metadata.name,HOST:.spec.host' --no-headers 2>/dev/null | while read name host; do
  echo "  $name: https://$host"
done
oc get route -n llm-serving -o custom-columns='NAME:.metadata.name,HOST:.spec.host' --no-headers 2>/dev/null | while read name host; do
  echo "  $name: https://$host"
done
oc get route -n mcp-server -o custom-columns='NAME:.metadata.name,HOST:.spec.host' --no-headers 2>/dev/null | while read name host; do
  echo "  $name: https://$host"
done
echo ""
echo "Verify with: bash $SCRIPT_DIR/verify.sh"
echo "Run demo:    bash $SCRIPT_DIR/demo.sh"
