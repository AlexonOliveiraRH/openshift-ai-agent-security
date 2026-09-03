# Detailed Setup Guide

## Summit Connect 2026 - OpenShift Lab Environment

This guide walks through every step required to deploy the complete demo
environment on an OpenShift 4.22 cluster. Each section includes verification
steps to confirm the component is working before proceeding.

> **Prerequisite**: Ensure you have completed the prerequisites listed in
> the [lab README](../README.md#prerequisites).

---

## Option A: Automated Setup with Ansible (Recommended)

The entire lab can be deployed and torn down using Ansible playbooks.
All roles use native Ansible modules (`kubernetes.core.k8s`, `kubernetes.core.helm`,
`ansible.builtin.uri`) for idempotency - no shell/command calls.

### Prerequisites

```bash
# Install required Ansible collections
cd ansible
ansible-galaxy collection install -r requirements.yml
```

### Configure Variables

Edit `ansible/inventory/group_vars/all.yml` to set your environment:
- `target_api_image`: your container image for the Target API
- `hf_token`: HuggingFace token (or set `HF_TOKEN` env var)
- `cluster_domain`: auto-detected if left empty

### Deploy

```bash
ansible-playbook deploy.yml -i inventory/hosts.yml
```

To deploy specific components only:

```bash
# Deploy only monitoring
ansible-playbook deploy.yml -i inventory/hosts.yml --tags monitoring

# Deploy only Keycloak + realm
ansible-playbook deploy.yml -i inventory/hosts.yml --tags keycloak
```

### Verify

```bash
ansible-playbook verify.yml -i inventory/hosts.yml
```

### Cleanup

```bash
ansible-playbook cleanup.yml -i inventory/hosts.yml
```

---

## Option B: Manual Step-by-Step Setup

Follow the steps below to deploy each component manually.

## Step 1: Create Namespaces

```bash
oc apply -f manifests/01-namespaces.yaml
```

This creates four namespaces:
- `keycloak` - RHBK identity provider
- `agent-demo` - Target API and monitoring
- `llm-serving` - LLM inference server
- `mcp-server` - Red Hat Kubernetes MCP Server

**Verify:**
```bash
oc get namespaces | grep -E 'keycloak|agent-demo|llm-serving|mcp-server'
```

---

## Step 2: Install Operators

Install the following operators via the OpenShift console (OperatorHub) or CLI:

### 2a. Red Hat build of Keycloak Operator

```bash
cat <<EOF | oc apply -f -
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  name: rhbk-operator
  namespace: keycloak
spec:
  channel: stable-v26
  name: rhbk-operator
  source: redhat-operators
  sourceNamespace: openshift-marketplace
  installPlanApproval: Automatic
EOF
```

**Verify:**
```bash
oc get csv -n keycloak | grep keycloak
# Should show: rhbk-operator.v26.x   Succeeded
```

### 2b. Red Hat build of OpenTelemetry Operator

Install from OperatorHub: search "Red Hat build of OpenTelemetry" and install
with default settings (all namespaces).

**Verify:**
```bash
oc get csv -n openshift-opentelemetry-operator | grep opentelemetry
```

### 2c. Cluster Observability Operator (COO)

Install from OperatorHub: search "Cluster Observability Operator" and install
with default settings. This provides the Perses CRDs and the UIPlugin CR for
enabling Perses dashboards in the OpenShift console.

**Verify:**
```bash
oc get csv -n openshift-operators | grep observability
oc api-resources | grep -E 'persesdashboard|uiplugin'
```

---

## Step 3: Deploy Red Hat build of Keycloak

The RHBK operator manages the Keycloak instance via a `Keycloak` CR
(`k8s.keycloak.org/v2beta1`).

```bash
oc apply -f manifests/02-keycloak.yaml -n keycloak
```

The manifest creates:
- A `Keycloak` CR with HTTP enabled and `proxy.headers: xforwarded`
- An OpenShift Route with edge TLS termination

**Wait for readiness:**
```bash
oc wait --for=condition=Ready keycloak/keycloak -n keycloak --timeout=300s
```

**Verify:**
```bash
oc get keycloak -n keycloak
oc get pods -n keycloak
oc get route keycloak -n keycloak

# Get admin credentials
ADMIN_USER=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.username}' | base64 -d)
ADMIN_PASS=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' | base64 -d)
echo "Admin: $ADMIN_USER / $ADMIN_PASS"

# Test Keycloak accessibility
KC_URL="https://$(oc get route keycloak -n keycloak -o jsonpath='{.spec.host}')"
curl -sk "$KC_URL/realms/master" | python3 -c "import sys,json; print(json.load(sys.stdin)['realm'])"
# Should print: master
```

---

## Step 4: Configure Keycloak Realm

The `setup-realm.sh` script creates the `agents` realm with:
- 4 client scopes: `deployments:read`, `deployments:write`, `secrets:read`, `secrets:write`
- `target-api` client (resource server for token introspection)
- `deployment-agent` client (scopes: `deployments:read`, `deployments:write` only)
- `admin-agent` client (all 4 scopes)
- Audience protocol mappers (required since RHBK 26.6.2)

```bash
export KEYCLOAK_URL="https://$(oc get route keycloak -n keycloak -o jsonpath='{.spec.host}')"
export ADMIN_USER="$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.username}' | base64 -d)"
export ADMIN_PASS="$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' | base64 -d)"

bash scripts/setup-realm.sh
```

**Verify token issuance:**
```bash
# Test deployment-agent token
curl -sk -X POST "$KEYCLOAK_URL/realms/agents/protocol/openid-connect/token" \
  -d "grant_type=client_credentials" \
  -d "client_id=deployment-agent" \
  -d "client_secret=deployment-agent-secret" \
  | python3 -c "import sys,json; t=json.load(sys.stdin); print('Token obtained, scopes:', t.get('scope','N/A'))"
# Should print: Token obtained, scopes: deployments:read deployments:write
```

---

## Step 5: Deploy Target API

The Target API runs in two modes:
- **Unsecured** (`REQUIRE_AUTH=false`): accepts all requests without authentication
- **Secured** (`REQUIRE_AUTH=true`): validates tokens via RHBK introspection

The manifest uses a pre-built container image and overrides the application
code via a ConfigMap mount. This approach avoids rebuilding the container
image when the code changes.

```bash
oc apply -f manifests/03-target-api.yaml -n agent-demo
```

**Key configuration details:**

The secured Target API deployment includes:
- `KEYCLOAK_URL`: Internal service URL (`http://keycloak-service.keycloak.svc.cluster.local:8080`)
- `KEYCLOAK_FRONTEND_HOSTNAME`: External route hostname (for X-Forwarded headers)
- `KEYCLOAK_CLIENT_SECRET`: The `target-api` client secret from RHBK
- `ENABLE_OTEL=true`: Exports authorization metrics via OpenTelemetry
- `OTEL_EXPORTER_OTLP_ENDPOINT`: Points to the OTel Collector in `agent-demo`

The ConfigMap `target-api-code` contains `app.py` with the X-Forwarded headers
fix for cross-URL token introspection (see
[Troubleshooting](guide-troubleshooting.md#token-introspection-returns-active-false)).

**Verify:**
```bash
oc get pods -n agent-demo
oc get routes -n agent-demo

# Test unsecured endpoint
UNSECURED_URL="https://$(oc get route target-api-unsecured -n agent-demo -o jsonpath='{.spec.host}')"
curl -sk "$UNSECURED_URL/api/deployments" | python3 -m json.tool

# Test secured endpoint (should require auth)
SECURED_URL="https://$(oc get route target-api-secured -n agent-demo -o jsonpath='{.spec.host}')"
curl -sk "$SECURED_URL/api/deployments"
# Should return: {"error": "Missing or invalid Authorization header"}
```

---

## Step 6: Deploy LLM Server

The LLM server uses llama.cpp to serve IBM Granite 4.2 3B (Q4_K_M quantized,
~2.1 GB) on CPU. An init container downloads the model from HuggingFace.

### 6a. Create HuggingFace Token Secret

```bash
oc create secret generic hf-token \
  --from-literal=token=$HF_TOKEN \
  -n llm-serving
```

### 6b. Deploy llama.cpp Server

```bash
oc apply -f manifests/04-llm-server.yaml -n llm-serving
```

The deployment includes:
- **Init container** (`ubi9`): Downloads the GGUF model file using curl
- **Main container** (`ghcr.io/ggml-org/llama.cpp:server-b9994`): Serves the model
- **PVC** (`llm-models`, 5Gi): Stores the downloaded model
- **Service + Route**: Exposes the OpenAI-compatible API

### 6c. Wait for Model Download

The init container downloads ~2.1 GB. Monitor progress:

```bash
oc logs -f deployment/llm-server -c init-model -n llm-serving
# Wait until: "Model download complete"
```

Once the init container finishes, the llama.cpp server starts:

```bash
oc logs -f deployment/llm-server -c llama-cpp -n llm-serving
# Look for: "main: server is listening on 0.0.0.0:8080"
```

**Verify:**
```bash
oc get pods -n llm-serving
# Should show: llm-server-xxx   1/1   Running

# Test inference (from within the cluster or via route)
LLM_URL="https://$(oc get route llm-server -n llm-serving -o jsonpath='{.spec.host}')"
curl -sk "$LLM_URL/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Say hello in one word"}],"max_tokens":10}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['choices'][0]['message']['content'])"
```

Expected performance: ~14.6 tokens/sec on Intel Xeon Silver 4314 (CPU-only,
AVX-512). This is adequate for a 20-minute demo.

---

## Step 7: Deploy MCP Server

The Red Hat Kubernetes MCP Server is deployed via Helm from the official chart.

```bash
helm install mcp-server \
  oci://ghcr.io/red-hat-k8s-mcp/charts/kubernetes-mcp-server \
  --version 0.0.65 \
  -n mcp-server \
  -f manifests/05-mcp-server-values.yaml
```

After Helm deploys the chart, create a Route:

```bash
# Get the actual service name (Helm may prepend the release name)
SVC_NAME=$(oc get svc -n mcp-server -o jsonpath='{.items[0].metadata.name}')
oc create route edge mcp-server --service=$SVC_NAME -n mcp-server
```

**Verify:**
```bash
oc get pods -n mcp-server
oc get route mcp-server -n mcp-server
```

---

## Step 8: Deploy Monitoring Stack

The monitoring stack uses OpenShift's built-in user workload monitoring
(Prometheus) with three visualization options - all GA and officially supported:

1. **Observe > Metrics** - run PromQL queries against agent security metrics
2. **Observe > Alerting** - PrometheusRule fires alerts on scope violations
3. **Observe > Dashboards (Perses)** - visual dashboard with panels

Components deployed:
- `OpenTelemetryCollector` CR - receives OTLP metrics from the Target API
- `ServiceMonitor` - Prometheus scrapes the OTel Collector
- `PrometheusRule` - 4 alerts for agent security events
- `UIPlugin` (type: Monitoring) - enables Perses in the OCP console
- `PersesGlobalDatasource` - connects Perses to Thanos Querier
- `PersesDashboard` - agent security metrics dashboard

### 8a. Enable User Workload Monitoring

```bash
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
```

### 8b. Deploy All Monitoring Resources

The monitoring manifest deploys all components in one step:

```bash
oc apply -f manifests/06-monitoring.yaml
```

### 8c. Wait for Resources

```bash
# Wait for OTel Collector
oc wait --for=condition=Available deployment -l app.kubernetes.io/name=otel-collector-collector \
  -n agent-demo --timeout=120s

# Wait for Perses server (COO creates it in openshift-operators)
oc wait --for=condition=Ready pod -l app.kubernetes.io/name=perses \
  -n openshift-operators --timeout=120s
```

**Verify:**
```bash
# OTel Collector
oc get pods -n agent-demo -l app.kubernetes.io/name=otel-collector-collector
# Should show: otel-collector-xxx   Running

# Perses server (managed by COO in openshift-operators)
oc get pods -n openshift-operators -l app.kubernetes.io/name=perses
# Should show: perses-0   Running

# ServiceMonitor and PrometheusRule
oc get servicemonitor,prometheusrule -n agent-demo

# UIPlugin status
oc get uiplugin monitoring -o jsonpath='{.status.conditions[?(@.type=="Available")].status}'
# Should show: True

# Perses datasource and dashboard (both should be Available)
oc get persesglobaldatasource thanos-querier-global-datasource
oc get persesdashboard agent-security -n agent-demo
```

### 8d. Access Monitoring

Open the OpenShift console:

- **Observe > Metrics**: Enter PromQL queries to explore agent metrics.
  Example queries:
  - `sum by (decision) (agent_auth_requests_total)` - auth decisions overview
  - `sum(agent_scope_violations_total)` - total scope violations
  - `sum by (client_id, decision) (rate(agent_auth_requests_total[5m]))` - activity by agent

- **Observe > Alerting**: View the 4 agent security alerts (they fire after
  running demo scenarios that trigger scope violations).

- **Observe > Dashboards (Perses)**: Select the **"AI Agent Security Monitor"**
  dashboard. If it does not appear, do a hard refresh (Ctrl+Shift+R).

The dashboard and metrics will be empty until you run the demo scenarios -
each scenario generates `agent_auth_requests_total` and
`agent_scope_violations_total` metrics.

![Perses Dashboard - AI Agent Security Monitor](images/perses-dashboard-agent-security.png)

*Example: Perses dashboard after running all demo scenarios, showing Total
Violations, Authorization Decisions, Scope Violations, and Agent Activity.*

---

## Step 9: Verify Complete Environment

Run the verification script:

```bash
bash scripts/verify.sh
```

Or check manually:

```bash
echo "=== Keycloak ==="
oc get pods -n keycloak -o wide
oc get route keycloak -n keycloak

echo "=== Agent Demo ==="
oc get pods -n agent-demo -o wide
oc get routes -n agent-demo

echo "=== LLM Serving ==="
oc get pods -n llm-serving -o wide
oc get route llm-server -n llm-serving

echo "=== MCP Server ==="
oc get pods -n mcp-server -o wide
oc get route mcp-server -n mcp-server

echo "=== Monitoring ==="
oc get servicemonitor,prometheusrule -n agent-demo
oc get uiplugin monitoring
oc get persesdashboard -n agent-demo
oc get pods -n openshift-operators -l app.kubernetes.io/name=perses
```

All pods should be in `Running` state and all routes should be accessible.

---

## Next Steps

- Follow the [Demo Execution Guide](guide-demo.md) to run the three scenarios
- If you encounter issues, check the [Troubleshooting Guide](guide-troubleshooting.md)
