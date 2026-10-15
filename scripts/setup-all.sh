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
command -v python3 >/dev/null 2>&1 || err "python3 not found"
python3 -c "import yaml" 2>/dev/null \
  || err "PyYAML not found. Merging the shared cluster-monitoring-config safely needs a YAML parser: pip install PyYAML"
oc whoami >/dev/null 2>&1 || err "Not logged into OpenShift cluster"

CLUSTER_DOMAIN=$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}')
log "Cluster domain: $CLUSTER_DOMAIN"

OWNER_LABEL="agent-security-demo"
INVENTORY="$MANIFESTS_DIR/lab-objects.yml"
[ -f "$INVENTORY" ] || err "Object inventory not found: $INVENTORY"

# Step 0: refuse to provision over objects this lab does not own.
#
# "agent-demo", "llm-models", "hf-token", "target-api-secured" are ordinary
# names. If one of them is already taken, `oc apply` would overwrite the
# object *and* stamp the ownership label on it - after which cleanup would
# delete something that was here first. Checking on the way out is too
# late; the collision is refused here.
#
# The list is read from manifests/lab-objects.yml, the same file the
# Ansible preflight role uses, so the two cannot drift apart.
log "Step 0/7: Checking for name collisions with existing objects..."

CONFLICTS=""
CHECKED=0
PARSED=0
PF_ERR="$(mktemp)"
trap 'rm -f "$PF_ERR"' EXIT
while IFS='|' read -r KIND API NS NAME; do
  [ -n "${NAME:-}" ] || continue
  PARSED=$((PARSED + 1))
  [ -n "$NS" ] || continue          # namespaces are shareable; see below
  CHECKED=$((CHECKED + 1))
  # apiVersion "v1" is the core group (no group part); "apps/v1" is group
  # "apps". Qualifying the kind with its group avoids matching a CRD from
  # another group that happens to share the name.
  if [ "${API#*/}" = "$API" ]; then RES="$KIND"; else RES="$KIND.${API%%/*}"; fi
  # A failed query is not "no conflict". Swallowing it - the earlier
  # `2>/dev/null || continue` - meant a timeout, an RBAC refusal or a
  # momentary API outage read as a clear name, and the deploy went on to
  # apply over whatever was actually there and stamp its own label on it.
  # Only two outcomes let the check pass: the object is absent, or the CRD
  # does not exist so no object of that kind can.
  if ! OWNER="$(oc get "$RES" "$NAME" -n "$NS" \
       -o jsonpath='{.metadata.labels.app\.kubernetes\.io/created-by}' 2>"$PF_ERR")"; then
    if grep -qiE 'not *found|the server doesn.t have a resource type|could not find the requested resource' "$PF_ERR"; then
      continue
    fi
    err "Cannot determine whether $KIND/$NAME exists in $NS: $(cat "$PF_ERR")
Refusing to continue - a failed lookup is not proof that the name is free."
  fi
  [ "$OWNER" = "$OWNER_LABEL" ] && continue
  CONFLICTS="$CONFLICTS\n  - $KIND/$NAME in namespace $NS"
done < <(sed -n 's/^  - {.*kind: *"\?\([^",]*\)"\?, *api: *"\?\([^",]*\)"\?, *ns: *"\?\([^",}]*\)"\?, *name: *"\?\([^" }]*\)"\?.*}.*/\1|\2|\3|\4/p' "$INVENTORY")

# A regex that quietly matches fewer lines than the file holds would skip
# exactly the objects it is meant to protect, and the run would still look
# clean. Count the entries independently and require the two to agree.
ENTRIES="$(grep -c '^  - {.*kind:' "$INVENTORY")"
[ "$PARSED" -eq "$ENTRIES" ] || err "Parsed $PARSED of $ENTRIES entries in $INVENTORY - refusing to continue on a partial list"
[ "$CHECKED" -gt 0 ] || err "No namespaced objects found in $INVENTORY - refusing to continue blind"

if [ -n "$CONFLICTS" ]; then
  echo -e "${RED}${BOLD}[ERROR]${RESET}${RED} These objects already exist and were not created by this lab:${RESET}" >&2
  echo -e "${RED}$CONFLICTS${RESET}" >&2
  echo >&2
  echo "Deploying would overwrite them, and cleanup would later delete them." >&2
  echo "Remove them yourself, or retarget the lab to different namespaces" >&2
  echo "(manifests/lab-objects.yml and the namespaces in the manifests)." >&2
  exit 1
fi
log "  no collisions across $CHECKED object names"

# Step 1: Create namespaces
#
# Only the missing ones. A project that already exists belongs to whoever
# made it - applying the manifest over it would add the ownership label and
# make cleanup delete the project and everything in it.
log "Step 1/7: Creating namespaces..."
for NS in keycloak agent-demo llm-serving mcp-server; do
  if oc get namespace "$NS" >/dev/null 2>&1; then
    warn "  namespace $NS already exists - deploying into it, cleanup will not remove it"
  else
    oc create namespace "$NS" >/dev/null
    oc label namespace "$NS" \
      app.kubernetes.io/part-of="$OWNER_LABEL" \
      app.kubernetes.io/created-by="$OWNER_LABEL" --overwrite >/dev/null
    log "  created namespace $NS"
  fi
done

# Step 2: Deploy Keycloak
log "Step 2/7: Deploying Red Hat build of Keycloak..."
oc apply -f "$MANIFESTS_DIR/02-keycloak.yaml"
log "Waiting for Keycloak pod to be ready (this may take 2-3 minutes)..."
oc wait --for=condition=Ready pod -l app=keycloak -n keycloak --timeout=300s 2>/dev/null || \
  oc wait --for=condition=Ready pod -l app.kubernetes.io/name=keycloak -n keycloak --timeout=300s 2>/dev/null || \
  warn "Keycloak pod readiness check timed out - check manually with: oc get pods -n keycloak"

# Step 3: Configure Keycloak realm
log "Step 3/7: Configuring Keycloak realm and clients..."
# The operator names this Route itself (keycloak-ingress-xxxxx), so
# asking for one called "keycloak" always came up empty and the script
# fell back to guessing the hostname. Find it by host instead.
KEYCLOAK_ROUTE=$(oc get route -n keycloak \
  -o jsonpath='{range .items[?(@.spec.host)]}{.spec.host}{"\n"}{end}' 2>/dev/null \
  | grep '^keycloak-' | head -1)
if [ -z "$KEYCLOAK_ROUTE" ]; then
  err "No Keycloak Route found in the keycloak namespace.
Is the Keycloak CR ready?  oc get keycloak -n keycloak
Guessing the hostname here would only move the failure later."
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
  warn "Set HF_TOKEN and recreate:
    oc create secret generic hf-token -n llm-serving --from-literal=token=\$HF_TOKEN
    oc label secret hf-token -n llm-serving app.kubernetes.io/created-by=$OWNER_LABEL --overwrite"
  oc create secret generic hf-token -n llm-serving --from-literal=token=placeholder \
    --dry-run=client -o yaml | oc apply -f -
  oc label secret hf-token -n llm-serving "app.kubernetes.io/created-by=$OWNER_LABEL" --overwrite >/dev/null
else
  oc create secret generic hf-token -n llm-serving --from-literal=token="$HF_TOKEN" \
    --dry-run=client -o yaml | oc apply -f -
  oc label secret hf-token -n llm-serving "app.kubernetes.io/created-by=$OWNER_LABEL" --overwrite >/dev/null
fi
oc apply -f "$MANIFESTS_DIR/04-llm-server.yaml"
log "LLM model download may take 3-5 minutes. Check progress with:"
log "  oc logs -f deployment/llm-server -c download-model -n llm-serving"

# Step 6: Deploy MCP Server
log "Step 6/7: Deploying Red Hat Kubernetes MCP Server..."
# `helm install || helm upgrade` would silently upgrade a release named
# mcp-server that somebody else installed - and cleanup would then
# uninstall it. Same rule as the Ansible path: refuse a foreign release,
# label our own.
MCP_ANY="$(oc get secret -n mcp-server -l owner=helm,name=mcp-server \
             -o name 2>/dev/null | wc -l)"
MCP_OURS="$(oc get secret -n mcp-server \
             -l owner=helm,name=mcp-server,app.kubernetes.io/created-by=$OWNER_LABEL \
             -o name 2>/dev/null | wc -l)"
if [ "$MCP_ANY" -gt 0 ] && [ "$MCP_OURS" -eq 0 ]; then
  err "A Helm release named 'mcp-server' already exists in the mcp-server
namespace and was not installed by this lab. Upgrading it here would make
cleanup uninstall it later. Remove it yourself, or retarget the lab."
fi

if [ "$MCP_OURS" -gt 0 ]; then
  helm upgrade mcp-server oci://ghcr.io/containers/charts/kubernetes-mcp-server \
    -n mcp-server -f "$MANIFESTS_DIR/05-mcp-server-values.yaml"
else
  helm install mcp-server oci://ghcr.io/containers/charts/kubernetes-mcp-server \
    -n mcp-server -f "$MANIFESTS_DIR/05-mcp-server-values.yaml"
fi

# Mark the release so cleanup can tell it apart from someone else's.
for REL in $(oc get secret -n mcp-server -l owner=helm,name=mcp-server -o name 2>/dev/null); do
  oc label -n mcp-server "$REL" "app.kubernetes.io/created-by=$OWNER_LABEL" --overwrite >/dev/null
done

MCP_SVC=$(oc get svc -n mcp-server -l app.kubernetes.io/name=kubernetes-mcp-server -o name 2>/dev/null | head -1)
if [ -n "$MCP_SVC" ]; then
  MCP_SVC_NAME=$(basename "$MCP_SVC")
  if ! oc get route mcp-server -n mcp-server >/dev/null 2>&1; then
    oc create route edge mcp-server --service="$MCP_SVC_NAME" --port=8080 -n mcp-server
  fi
  # Without the label, the next run's preflight sees an unlabelled Route
  # and refuses the object this script created a moment ago.
  oc label route mcp-server -n mcp-server \
    "app.kubernetes.io/created-by=$OWNER_LABEL" --overwrite >/dev/null
fi

# Step 7: Deploy Monitoring
log "Step 7/7: Deploying monitoring stack (OTel + Alerting + Perses Dashboard)..."
# Enable user workload monitoring.
# cluster-monitoring-config is shared cluster-wide. Writing a literal
# data.config.yaml would discard whatever else is configured there -
# Prometheus retention, Alertmanager, node placement.
#
# Two rules here. A read failure must not be mistaken for "empty", or the
# merge would silently drop the existing settings; only a genuine NotFound
# means the object is absent. And the merge goes through a YAML parser,
# because flow style - "{}" or "{prometheusK8s: {retention: 15d}}" - is
# valid configuration that line-based editing turns into invalid YAML.

CMO_ERR="$(mktemp)"
CMO_CURRENT=""
CMO_EXISTS=yes
if ! CMO_CURRENT="$(oc get cm cluster-monitoring-config -n openshift-monitoring \
      -o jsonpath='{.data.config\.yaml}' 2>"$CMO_ERR")"; then
  if grep -qi 'not *found' "$CMO_ERR"; then
    CMO_EXISTS=no
    CMO_CURRENT=""
  else
    err "Cannot read cluster-monitoring-config: $(cat "$CMO_ERR")"
    err "Refusing to continue - writing it blind would discard existing settings."
    rm -f "$CMO_ERR"
    exit 1
  fi
fi
rm -f "$CMO_ERR"

CMO_TMP="$(mktemp)"

# Merge semantically, with a YAML parser.
#
# An earlier version did this with grep/sed to avoid the PyYAML dependency.
# That only works if the existing config is a block mapping. A cluster whose
# cluster-monitoring-config holds flow style - "{}" or
# "{prometheusK8s: {retention: 15d}}", both perfectly valid - got
#
#     {}
#     enableUserWorkload: true
#
# appended, which is not YAML at all, and the script reported success. The
# dependency is the lesser problem, so it is declared and checked instead of
# worked around.
printf '%s' "$CMO_CURRENT" | python3 -c '
import sys, yaml

current = yaml.safe_load(sys.stdin.read())
if current is None:
    current = {}
if not isinstance(current, dict):
    sys.exit(f"existing config.yaml is a {type(current).__name__}, not a mapping")

current["enableUserWorkload"] = True
rendered = yaml.safe_dump(current, default_flow_style=False, sort_keys=False)

# Read back what is about to be written. A merge that produces something
# the parser cannot read, or that lost a key, must not reach the cluster.
reparsed = yaml.safe_load(rendered)
assert reparsed == current, "re-parsing the merged config did not round-trip"
sys.stdout.write(rendered)
' > "$CMO_TMP" || err "Failed to merge cluster-monitoring-config - nothing was written"

if [ "$CMO_EXISTS" = no ]; then
  log "cluster-monitoring-config does not exist; creating it (cleanup may remove it)"
else
  log "cluster-monitoring-config exists; merging enableUserWorkload and keeping the rest"
fi

oc create configmap cluster-monitoring-config -n openshift-monitoring \
  --from-file=config.yaml="$CMO_TMP" --dry-run=client -o yaml | oc apply -f -
rm -f "$CMO_TMP"

if [ "$CMO_EXISTS" = no ]; then
  oc label cm cluster-monitoring-config -n openshift-monitoring \
    app.kubernetes.io/created-by=agent-security-demo --overwrite >/dev/null
fi

# Apply namespace-scoped resources (OTel, ServiceMonitor, PrometheusRule, PersesDashboard)
cat "$MANIFESTS_DIR/06-monitoring.yaml" | oc apply -f -

# UIPlugin and PersesGlobalDatasource are cluster-scoped and shareable.
# Create them only when genuinely absent - a connection or RBAC error is
# not absence, and applying on top of someone else's object would change a
# cluster-wide resource.
apply_shared_if_absent() {
  local kind="$1" name="$2" file="$3" errf
  errf="$(mktemp)"
  if oc get "$kind" "$name" >/dev/null 2>"$errf"; then
    log "$kind/$name already exists; leaving it as-is"
  elif grep -qi 'not *found' "$errf"; then
    oc apply -f "$MANIFESTS_DIR/$file"
  else
    err "Cannot determine whether $kind/$name exists: $(cat "$errf")"
    rm -f "$errf"
    exit 1
  fi
  rm -f "$errf"
}
apply_shared_if_absent uiplugin monitoring 06a-ui-plugin.yaml
apply_shared_if_absent persesglobaldatasource thanos-querier-global-datasource 06b-perses-datasource.yaml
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
