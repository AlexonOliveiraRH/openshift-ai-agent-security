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

> **Do not apply the manifest blindly.** `manifests/01-namespaces.yaml`
> carries `app.kubernetes.io/created-by: agent-security-demo`, and `oc
> apply` adds labels to objects that already exist. Applying it over a
> project that was already on the cluster marks it as the lab's - and
> cleanup deletes namespaces carrying that label, along with everything
> inside them. Create only the ones that are missing:

```bash
for NS in keycloak agent-demo llm-serving mcp-server; do
  ERR="$(mktemp)"
  if oc get namespace "$NS" >/dev/null 2>"$ERR"; then
    echo "$NS already exists - deploying into it; cleanup will not remove it"
  elif ! grep -qi 'not *found' "$ERR"; then
    # A failed query is not an absent namespace. Labelling on a guess is
    # how a project that was already there gets marked as the lab's - and
    # cleanup deletes what carries that label.
    echo "Could not determine whether $NS exists: $(cat "$ERR")" >&2
    echo "Stopping - fix the access first." >&2
    rm -f "$ERR"; break
  else
    # Label only after the create actually succeeded. If it comes back
    # AlreadyExists, the namespace was someone else's all along.
    if oc create namespace "$NS"; then
      oc label namespace "$NS" \
        app.kubernetes.io/part-of=agent-security-demo \
        app.kubernetes.io/created-by=agent-security-demo
    else
      echo "$NS could not be created - not labelling it" >&2
    fi
  fi
  rm -f "$ERR"
done
```

This is what `scripts/setup-all.sh` and the `namespaces` Ansible role do.
Use `oc apply -f manifests/01-namespaces.yaml` only on a cluster where you
know none of these four names is taken.

The four namespaces are:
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
oc get route -n keycloak

# Get admin credentials
ADMIN_USER=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.username}' | base64 -d)
ADMIN_PASS=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' | base64 -d)
echo "Admin: $ADMIN_USER / $ADMIN_PASS"

# Test Keycloak accessibility
# The RHBK operator names this Route itself (keycloak-ingress-xxxxx),
# so look it up by its host rather than by a name the lab does not
# choose. Taking `oc get route keycloak` on faith exported
# KEYCLOAK_URL="https://" and broke setup-realm.sh's own detection.
KC_HOST="$(oc get route -n keycloak \
  -o jsonpath='{range .items[?(@.spec.host)]}{.spec.host}{"\n"}{end}' \
  | grep '^keycloak-' | head -1)"
if [ -z "$KC_HOST" ]; then
  echo "No Keycloak Route found in the keycloak namespace." >&2
  return 2>/dev/null || exit 1
fi
KC_URL="https://$KC_HOST"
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
KC_HOST="$(oc get route -n keycloak \
  -o jsonpath='{range .items[?(@.spec.host)]}{.spec.host}{"\n"}{end}' \
  | grep '^keycloak-' | head -1)"
# Warning and carrying on exported KEYCLOAK_URL="https://" - exactly
# the broken value the lookup was added to avoid. Stop instead.
if [ -z "$KC_HOST" ]; then
  echo "No Keycloak Route found in the keycloak namespace." >&2
  echo "Is the Keycloak CR ready? oc get keycloak -n keycloak" >&2
  return 2>/dev/null || exit 1
fi
export KEYCLOAK_URL="https://$KC_HOST"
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
# Label only on a successful create. If this comes back AlreadyExists,
# the Secret is someone else's, and labelling it would hand it to
# cleanup. Everything the lab creates carries the label; preflight
# refuses an unlabelled object with one of the lab's names next run.
if oc create secret generic hf-token \
     --from-literal=token=$HF_TOKEN \
     -n llm-serving; then
  oc label secret hf-token -n llm-serving \
    app.kubernetes.io/created-by=agent-security-demo
else
  echo "hf-token already exists and was not created here - not labelling it." >&2
fi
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

> **Check for an existing release first.** `helm install` on a release
> name that is already taken fails, but `helm upgrade` would quietly take
> over someone else's release - and cleanup uninstalls releases marked as
> the lab's. Establish ownership deliberately:

```bash
# Printing a warning and carrying on is not a guard: the labelling below
# would then mark somebody else's release as the lab's, and cleanup
# uninstalls what carries that label. Stop instead.
ERR="$(mktemp)"
if oc get secret -n mcp-server -l owner=helm,name=mcp-server \
     -o name 2>"$ERR" | grep -q .; then
  echo "A Helm release named mcp-server already exists in this namespace." >&2
  echo "Remove it, or point the lab at a different namespace. Not labelling" >&2
  echo "it: cleanup deletes what carries the lab's label." >&2
elif [ -s "$ERR" ] && ! grep -qi 'not *found' "$ERR"; then
  echo "Could not check for an existing release: $(cat "$ERR")" >&2
  echo "Stopping - fix the access first." >&2
else
  if helm install mcp-server \
       oci://ghcr.io/containers/charts/kubernetes-mcp-server \
       --version 0.1.0 \
       -n mcp-server \
       -f manifests/05-mcp-server-values.yaml; then
    # Label only the release this command just installed.
    for REL in $(oc get secret -n mcp-server -l owner=helm,name=mcp-server -o name); do
      oc label -n mcp-server "$REL" \
        app.kubernetes.io/created-by=agent-security-demo --overwrite
    done
  fi
fi
rm -f "$ERR"
```

After Helm deploys the chart, create a Route and label it:

```bash
# Get the actual service name (Helm may prepend the release name)
SVC_NAME=$(oc get svc -n mcp-server -o jsonpath='{.items[0].metadata.name}')
# Again, label only what this command created.
if oc create route edge mcp-server --service=$SVC_NAME -n mcp-server; then
  oc label route mcp-server -n mcp-server \
    app.kubernetes.io/created-by=agent-security-demo
else
  echo "A Route named mcp-server already exists - not labelling it." >&2
fi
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

> **This edits a shared, cluster-wide object.** `cluster-monitoring-config`
> may already carry Prometheus retention, Alertmanager settings or node
> placement for this cluster. Writing a literal `data.config.yaml` discards
> all of it.

**First, look at what is there.** Run this before you change anything:

```bash
oc get cm cluster-monitoring-config -n openshift-monitoring \
  -o jsonpath='{.data.config\.yaml}'
```

Three outcomes, and they are not the same thing:

| What you see | What it means |
|---|---|
| `Error ... "cluster-monitoring-config" not found` | The object does not exist. You will create it - set `CMO_EXISTED=no` before continuing. |
| Some YAML | It exists and holds settings you must keep. |
| Any other error (connection, forbidden) | You do not know what is there. **Stop** - fix the access first. A failed read is not an empty config, and treating it as one is how the existing settings get destroyed. |

**Then add the single key, keeping the rest.** This goes through a YAML
parser. Line-based editing looks sufficient because `enableUserWorkload`
is a top-level key, but it only works on block-style mappings: a config
written in flow style - `{}` or `{prometheusK8s: {retention: 15d}}`, both
valid - becomes

```yaml
{}
enableUserWorkload: true
```

which is not YAML at all, and the edit reports success. `PyYAML` is
required for this step:

```bash
python3 -c "import yaml" || { echo "pip install PyYAML" >&2; exit 1; }

CMO_FILE="$(mktemp)"
CMO_ERR="$(mktemp)"

# Read and check separately. Piping `oc` into the parser hides its exit
# code: a 403 produced empty input, the parser happily emitted a config
# containing only enableUserWorkload, and applying that discards
# everything the cluster had.
if CMO_CURRENT="$(oc get cm cluster-monitoring-config -n openshift-monitoring \
      -o jsonpath='{.data.config\.yaml}' 2>"$CMO_ERR")"; then
  CMO_EXISTED=yes
elif grep -qi 'not *found' "$CMO_ERR"; then
  CMO_EXISTED=no
  CMO_CURRENT=""
else
  echo "Cannot read cluster-monitoring-config: $(cat "$CMO_ERR")" >&2
  echo "Stop here - writing it blind would discard the existing settings." >&2
  rm -f "$CMO_FILE" "$CMO_ERR"
  return 2>/dev/null || exit 1
fi
rm -f "$CMO_ERR"

printf '%s' "$CMO_CURRENT" \
  | python3 -c '
import sys, yaml

current = yaml.safe_load(sys.stdin.read())
if current is None:
    current = {}
if not isinstance(current, dict):
    sys.exit(f"existing config.yaml is a {type(current).__name__}, not a mapping")

current["enableUserWorkload"] = True
rendered = yaml.safe_dump(current, default_flow_style=False, sort_keys=False)

# Read back what is about to be written: a merge that loses a key, or
# that the parser cannot read, must not reach the cluster.
assert yaml.safe_load(rendered) == current, "merged config did not round-trip"
sys.stdout.write(rendered)
' > "$CMO_FILE" || { echo "merge failed - nothing was written" >&2; rm -f "$CMO_FILE"; }

cat "$CMO_FILE"          # confirm your existing settings are still here
```

Only when that output looks right, apply it:

```bash
oc create configmap cluster-monitoring-config -n openshift-monitoring \
  --from-file=config.yaml="$CMO_FILE" \
  --dry-run=client -o yaml | oc apply -f -
rm -f "$CMO_FILE"
```

> `CMO_EXISTED` above is set from the actual outcome of the read, not
> from a guess: `yes` when the ConfigMap was there, `no` only on a
> confirmed NotFound, and the block stops on anything else. The
> scripted path (`scripts/setup-all.sh`) makes the same distinction.

If the ConfigMap **did not exist before you started** - that is, the read
in the first step returned NotFound - label it so cleanup can remove it:

```bash
# Only if $CMO_EXISTED is "no". Labelling a ConfigMap that was already
# there marks the cluster's monitoring config as the lab's, and cleanup
# deletes what carries that label. The condition is the whole point of
# this step, not a formality.
if [ "${CMO_EXISTED:-yes}" = "no" ]; then
  oc label cm cluster-monitoring-config -n openshift-monitoring \
    app.kubernetes.io/created-by=agent-security-demo
else
  echo "cluster-monitoring-config was already on this cluster - not labelling it."
fi
```

### 8b. Deploy All Monitoring Resources

The namespace-scoped resources deploy in one step:

```bash
oc apply -f manifests/06-monitoring.yaml
```

`UIPlugin` and `PersesGlobalDatasource` are cluster-scoped and shareable, so
they live in their own files and are applied **only when absent** -
reconfiguring an existing one would change a cluster-wide object that may
belong to another workload:

```bash
# `oc get ... || oc apply ...` applies on any failure, a 403 or a
# timeout included - so a query you were not allowed to make reads as
# "it is not there" and the apply reconfigures a cluster-wide object.
apply_if_absent() {
  local kind="$1" name="$2" file="$3" err
  err="$(mktemp)"
  if oc get "$kind" "$name" >/dev/null 2>"$err"; then
    echo "$kind/$name exists - leaving it as-is"
  elif grep -qi 'not *found' "$err"; then
    oc apply -f "$file"
  else
    echo "Cannot tell whether $kind/$name exists: $(cat "$err")" >&2
    echo "Not applying - fix the access first." >&2
  fi
  rm -f "$err"
}

apply_if_absent uiplugin monitoring manifests/06a-ui-plugin.yaml
apply_if_absent persesglobaldatasource thanos-querier-global-datasource \
  manifests/06b-perses-datasource.yaml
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

Essa etapa verifica recursos e endpoints. Para validar também o transporte
das métricas, execute na raiz do repositório:

```bash
python3 scripts/verify_metrics.py
```

Veja os pré-requisitos, os critérios de aceitação e o diagnóstico de
instâncias sobrepostas no [guia de validação](guide-validation-metrics.md).
O modo `--compare` é diagnóstico e não pode ser usado como aprovação do lab.

Or check manually:

```bash
echo "=== Keycloak ==="
oc get pods -n keycloak -o wide
oc get route -n keycloak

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
