# Quem autorizou esse agente? - Lab Setup Guide

## Securing AI Agents on OpenShift with Red Hat build of Keycloak

**Summit Connect 2026 - Sao Paulo, Brazil - November 10, 2026**

AI agents are gaining autonomous access to Kubernetes clusters through the
Model Context Protocol (MCP), capable of listing deployments, creating
resources, and even accessing secrets - often with no identity control or
scope limitation. This lab demonstrates the problem live on an OpenShift 4.22
cluster and shows how to solve it using Red Hat build of Keycloak (RHBK)
with scoped OAuth2 tokens.

---

## The Problem

When AI agents operate without identity controls:

- **No identity**: Agents act as anonymous actors across service boundaries
- **No authorization**: Every API endpoint and MCP tool is accessible without restriction
- **No audit trail**: Logs show `UNKNOWN (no auth)` - impossible to trace who did what
- **No scope limits**: An agent asked to list deployments can also read secrets, delete resources, or escalate privileges
- **Compliance gap**: Regulated industries cannot accept "we don't know who did it"

## The Solution

Use Red Hat build of Keycloak as the agent identity provider with OAuth2
Client Credentials Flow:

```
                          OAuth2 Client Credentials Flow
                          ==============================

  ┌──────────┐     1. Authenticate      ┌─────────────────┐
  │ AI Agent │ ─────────────────────────>│  RHBK (Keycloak) │
  │          │     client_id + secret    │  Identity Provider│
  │          │ <─────────────────────────│                   │
  │          │     2. Access Token       └─────────────────┘
  │          │        (with scopes)              │
  │          │                                   │ 4. Introspect
  │          │     3. API Request                │    token
  │          │        + Bearer Token             │
  │          │ ─────────────────────────>┌───────┴─────────┐
  │          │                          │  Target API /    │
  │          │ <─────────────────────── │  MCP Server      │
  │          │     5. Response          │  (Policy         │
  └──────────┘     (allowed or denied)  │   Enforcement)   │
                                        └─────────────────┘
```

**Key principle**: Authorization happens outside the LLM. The LLM decides
what it *wants* to do. The authorization policy decides what it is *allowed*
to do.

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────────┐
│                     OpenShift 4.22 Cluster                              │
│                                                                         │
│  ┌─────────────────────────────────────────────────────────────────┐    │
│  │ Namespace: keycloak                                             │    │
│  │  ┌────────────────────────────────────────┐                     │    │
│  │  │ RHBK 26.6 (Operator-managed)           │                     │    │
│  │  │ Keycloak CR -> PostgreSQL + Keycloak   │                     │    │
│  │  │ Realm: agents                          │                     │    │
│  │  │ Clients: deployment-agent, admin-agent │                     │    │
│  │  └────────────────────────────────────────┘                     │    │
│  └─────────────────────────────────────────────────────────────────┘    │
│                                                                         │
│  ┌─────────────────────────────────────────────────────────────────┐    │
│  │ Namespace: agent-demo                                           │    │
│  │  ┌──────────────────┐  ┌──────────────────┐                     │    │
│  │  │ Target API       │  │ Target API       │                     │    │
│  │  │ (Unsecured)      │  │ (Secured)        │                     │    │
│  │  │ REQUIRE_AUTH=    │  │ REQUIRE_AUTH=    │                     │    │
│  │  │   false          │  │   true           │                     │    │
│  │  └──────────────────┘  └──────────────────┘                     │    │
│  │  ┌──────────────────┐  ┌──────────────────┐                     │    │
│  │  │ OTel Collector   │  │ Perses Dashboard │                     │    │
│  │  │ (Red Hat build)  │  │ (via COO 1.5)    │                     │    │
│  │  └──────────────────┘  └──────────────────┘                     │    │
│  └─────────────────────────────────────────────────────────────────┘    │
│                                                                         │
│  ┌──────────────────────────────┐  ┌──────────────────────────────┐    │
│  │ Namespace: llm-serving       │  │ Namespace: mcp-server        │    │
│  │  ┌────────────────────┐      │  │  ┌────────────────────┐      │    │
│  │  │ llama.cpp Server   │      │  │  │ Red Hat Kubernetes │      │    │
│  │  │ + Granite 4.2 3B   │      │  │  │ MCP Server v0.1.0 │      │    │
│  │  │ Q4_K_M (CPU)       │      │  │  │ (Helm deployed)   │      │    │
│  │  │ ~14.6 tok/s        │      │  │  └────────────────────┘      │    │
│  │  └────────────────────┘      │  └──────────────────────────────┘    │
│  └──────────────────────────────┘                                      │
│                                                                         │
│  ┌──────────────────────────────────────────────────────────────────┐   │
│  │ OpenShift User Workload Monitoring (Prometheus)                  │   │
│  │ ServiceMonitor -> scrapes Target API OTel metrics               │   │
│  └──────────────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────────────┘

External (from presenter laptop or debug pod):
  ┌──────────────────┐  ┌──────────────────┐  ┌──────────────────┐
  │ agent.py         │  │ llm_agent.py     │  │ mcp_llm_agent.py │
  │ (REST Agent)     │  │ (LLM Agent)      │  │ (MCP Agent)      │
  └──────────────────┘  └──────────────────┘  └──────────────────┘
```

### Red Hat Products Used

| Product | Version | Purpose |
|---------|---------|---------|
| Red Hat OpenShift | 4.22 | Container platform |
| Red Hat build of Keycloak (RHBK) | 26.6 | Agent identity provider (OAuth2) |
| Red Hat Kubernetes MCP Server | 0.1.0 | MCP tool server for K8s operations |
| Red Hat build of OpenTelemetry | 3.10 | Metrics collection (OTel Collector) |
| Red Hat build of Perses (COO) | 1.5 | Dashboard visualization |
| IBM Granite 4.2 3B | Q4_K_M | LLM for agent reasoning (via llama.cpp) |

---

> **The MCP scenarios do not run against the chart this lab deploys.**
> `kubernetes-mcp-server` 0.1.0 exposes the Kubernetes API - `pods_list`,
> `resources_get`, `namespaces_list` and 16 more. It does not implement
> `list_deployments`, `list_secrets` or `get_audit_log`, which is what
> `agent/mcp_llm_agent.py` calls. Verified against the deployed server on
> 15 October 2026.
>
> The agent detects this after `tools/list` and reports `INCONCLUSIVE`
> (exit 2) rather than calling tools that are not there. `scripts/demo.sh`
> exits 2 when an MCP scenario is skipped.
>
> The REST scenarios - `agent/agent.py` and `agent/llm_agent.py` - are
> unaffected and demonstrate the authorization story end to end. Closing
> the MCP gap is an open architecture decision, not a bug fix: it needs
> either a small MCP server that fronts the Target API with those three
> tools, or dropping MCP from the demo.

## Prerequisites

- OpenShift 4.22 cluster with cluster-admin access
- `oc` CLI configured and logged in
- `helm` CLI installed (v3.x)
- `ansible-playbook` plus the collections in `ansible/requirements.yml`
  (also required by `scripts/cleanup.sh`, which delegates to the playbook)
- HuggingFace token (for model download) - export as `$HF_TOKEN`
- Internet access from the cluster (for image pulls and model download)
- **A node with 4Gi of memory free**, not merely allocatable, for the LLM
  server. See below.

```bash
# Quick check
oc version
helm version
echo $HF_TOKEN
oc whoami
```

### Memory: the prerequisite that bites on compact clusters

The LLM server requests 4Gi. On a compact cluster - three control-plane
nodes also running workloads - OpenShift's own components can already
request most of what the nodes have, and the pod never schedules. The only
symptom is `Pending` with `Insufficient memory`, after the deploy has spent
its full ten-minute rollout timeout waiting for it.

Check before you start:

```bash
oc describe nodes | grep -A6 "Allocated resources" | grep -i memory
```

Compare the requested percentage against each node's allocatable memory. If
no node has 4Gi free, deploy will refuse to start and tell you how much it
is short by - it does not wait for a pod that cannot be scheduled.

Measured on a 3-node compact cluster (15Gi allocatable per node): OpenShift
core components requested 34.3Gi of the 43.5Gi available, leaving at most
3.0Gi on the roomiest node. The lab did not fit. Options are to add a
worker node, or to lower the request in `manifests/04-llm-server.yaml` and
`llm_server_memory_request` together - bearing in mind that llama.cpp needs
room for the model file plus the KV cache, so too low trades a `Pending`
pod for an `OOMKilled` one.

---

## Quick Start with Ansible (Recommended)

The entire lab can be deployed with a single command using Ansible. All roles
use native Ansible modules (`kubernetes.core.k8s`, `kubernetes.core.helm`,
`ansible.builtin.uri`) for full idempotency.

```bash
# 1. Install required Ansible collections
cd ansible
ansible-galaxy collection install -r requirements.yml

# 2. Configure variables (edit as needed)
vi inventory/group_vars/all.yml

# 3. Deploy everything
ansible-playbook deploy.yml -i inventory/hosts.yml

# 4. Verify
ansible-playbook verify.yml -i inventory/hosts.yml

# 5. Validar o transporte das métricas, a partir da raiz do repositório
cd ..
python3 scripts/verify_metrics.py

# 6. Cleanup when done
cd ansible
ansible-playbook cleanup.yml -i inventory/hosts.yml
```

> **Note**: Before running, install 3 operators from OperatorHub:
> **Red Hat build of Keycloak**, **Red Hat build of OpenTelemetry**, and
> **Cluster Observability Operator (COO)**.

> **Deploy starts with a preflight check and will refuse to run if it
> finds a collision.** The lab uses names like `target-api-secured`,
> `llm-models` and `hf-token`. If any of them is already taken by an
> object the lab did not create, `deploy.yml` stops before writing
> anything and lists what it found. This is deliberate: applying over
> someone else's object would also stamp the lab's ownership label on it,
> and cleanup would then delete it. Deploying into a project that already
> exists is fine - only objects *inside* the namespaces are refused, and a
> pre-existing namespace is left unlabelled so cleanup keeps it.
>
> The object list lives in
> [`manifests/lab-objects.yml`](manifests/lab-objects.yml), shared by the
> Ansible and Bash paths so they cannot disagree.

For manual step-by-step setup or more details, see
[docs/guide-setup.md](docs/guide-setup.md).

---

## Manual Step-by-Step Setup

> For detailed instructions with verification steps, see
> [docs/guide-setup.md](docs/guide-setup.md)

### 1. Install Operators

Install these operators from OperatorHub (Operator Lifecycle Manager):

- **Red Hat build of Keycloak** (rhbk-operator) - `keycloak` namespace
- **Red Hat build of OpenTelemetry** - `openshift-opentelemetry-operator` namespace
- **Cluster Observability Operator (COO)** - cluster-scoped (provides Perses)

### 2. Deploy RHBK

```bash
oc new-project keycloak
oc apply -f manifests/02-keycloak.yaml -n keycloak
oc wait --for=condition=Ready keycloak/keycloak -n keycloak --timeout=300s
```

### 3. Configure Keycloak Realm

```bash
# The RHBK operator names this Route itself, so find it by host.
export KEYCLOAK_URL="https://$(oc get route -n keycloak \
  -o jsonpath='{range .items[?(@.spec.host)]}{.spec.host}{"\n"}{end}' \
  | grep '^keycloak-' | head -1)"
export ADMIN_USER="temp-admin"
export ADMIN_PASS="$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' | base64 -d)"
bash scripts/setup-realm.sh
```

### 4. Deploy Target API

```bash
oc new-project agent-demo
oc apply -f manifests/03-target-api.yaml -n agent-demo
```

### 5. Deploy LLM Server

```bash
oc new-project llm-serving
oc create secret generic hf-token --from-literal=token=$HF_TOKEN -n llm-serving
oc apply -f manifests/04-llm-server.yaml -n llm-serving
```

### 6. Deploy MCP Server

```bash
oc new-project mcp-server
helm install mcp-server oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  --version 0.1.0 -n mcp-server \
  -f manifests/05-mcp-server-values.yaml
```

### 7. Deploy Monitoring Stack

Namespace-scoped resources - the OTel Collector, ServiceMonitor,
PrometheusRule and PersesDashboard:

```bash
oc apply -f manifests/06-monitoring.yaml
```

`UIPlugin` and `PersesGlobalDatasource` are cluster-scoped and shared. If
the cluster already has them they belong to something else - apply yours
only when they are absent, or you will reconfigure a cluster-wide object:

```bash
# `oc get ... || oc apply ...` applies on any failure, including a 403 or
# a timeout - so a query you were not allowed to make became "it is not
# there" and the apply reconfigured a cluster-wide object. Confirm the
# absence specifically.
apply_if_absent() {
  local kind="$1" name="$2" file="$3" err
  err="$(mktemp)"
  if oc get "$kind" "$name" >/dev/null 2>"$err"; then
    echo "$kind/$name already exists - leaving it as-is"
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

This step also needs user workload monitoring enabled on the cluster, which
means merging one key into the shared `cluster-monitoring-config` rather
than overwriting it. The procedure, including what to check before you
change anything, is in
[docs/guide-setup.md, Step 8a](docs/guide-setup.md#8a-enable-user-workload-monitoring).
The Ansible path and `scripts/setup-all.sh` already do all of this.

### 8. Verify All Components

```bash
bash scripts/verify.sh
```

### Testes de regressão sem cluster

A suíte cobre os agentes, a auditoria, os manifestos e o verificador de
métricas. Requer Python 3 e PyYAML; os testes de integração locais usam
endereços de loopback. Execute a descoberta completa para incluir também
as regressões de identidade e baseline:

```bash
python3 -m unittest discover -s tests -v
```

Esses testes não substituem a execução no OpenShift. Para conferir o
caminho Target API → OpenTelemetry → Prometheus/Thanos, siga a
[validação de observabilidade](docs/guide-validation-metrics.md).
O verificador exige uma única instância exportadora estável, baseline
para cada série esperada e identidade válida em todos os snapshots.

---

## Project Structure

```
├── README.md                          # This file
├── demo-quick-reference.md            # One-page demo cheat sheet
├── ansible/                           # Ansible automation (recommended)
│   ├── deploy.yml                     # Deploy all components
│   ├── cleanup.yml                    # Remove all resources
│   ├── verify.yml                     # Verify environment
│   ├── requirements.yml               # Ansible Galaxy collections
│   ├── inventory/
│   │   ├── hosts.yml                  # Inventory (localhost)
│   │   └── group_vars/all.yml         # All configurable variables
│   └── roles/
│       ├── namespaces/                # Create namespaces
│       ├── keycloak/                  # Deploy RHBK (Keycloak CR)
│       ├── keycloak_realm/            # Configure realm, clients, scopes
│       ├── target_api/                # Deploy Target API (secured + unsecured)
│       ├── llm_server/                # Deploy llama.cpp + Granite model
│       ├── mcp_server/                # Deploy MCP Server (Helm)
│       ├── monitoring/                # Deploy OTel + Perses + alerts
│       └── preflight/                 # Refuse to overwrite objects the lab does not own
├── manifests/
│   ├── 01-namespaces.yaml             # Namespace definitions
│   ├── 02-keycloak.yaml               # RHBK Keycloak CR
│   ├── 03-target-api.yaml             # Target API deployments + routes
│   ├── 04-llm-server.yaml             # llama.cpp + Granite 4.2 3B
│   ├── 05-mcp-server-values.yaml      # Helm values for MCP Server
│   ├── 06-monitoring.yaml             # OTel + dashboard + PrometheusRule
│   ├── 06a-ui-plugin.yaml             # UIPlugin (cluster-scoped, shared)
│   └── 06b-perses-datasource.yaml     # Perses datasource (cluster-scoped, shared)
├── tests/
│   └── test_regression.py             # Parser and audit-trail regressions
├── scripts/
│   ├── setup-all.sh                   # Full automated setup (bash)
│   ├── setup-realm.sh                 # Keycloak realm configuration
│   ├── demo.sh                        # Demo runner (all scenarios)
│   ├── verify.sh                      # Verify all components
│   └── cleanup.sh                     # Teardown (wraps ansible/cleanup.yml)
├── agent/
│   ├── agent.py                       # Simple REST agent (no LLM)
│   ├── llm_agent.py                   # LLM-powered REST agent
│   └── mcp_llm_agent.py              # LLM-powered MCP agent
├── target-api/
│   ├── app.py                         # Target API source code
│   └── Containerfile                  # Container build file
└── docs/
    ├── guide-setup.md                 # Detailed setup guide
    ├── guide-demo.md                  # Demo execution guide
    ├── guide-troubleshooting.md       # Troubleshooting guide
    └── images/                        # Screenshots and diagrams
```

---

## Key Concepts

| Concept | Implementation |
|---------|---------------|
| Agent Identity | Each agent is an OAuth2 client in RHBK with `client_id` + `client_secret` |
| Scoped Authorization | Custom client scopes: `deployments:read`, `deployments:write`, `secrets:read`, `secrets:write` |
| Token Flow | Client Credentials grant (RFC 6749) - machine-to-machine, no human in the loop |
| Token Validation | Server-side introspection via RHBK's `/token/introspect` endpoint |
| Audience Validation | Protocol mapper adds `target-api` to token `aud` claim (required since RHBK 26.6.2) |
| Cross-URL Fix | X-Forwarded-Proto/Host headers ensure issuer match across external/internal URLs |
| Monitoring | OTel counters (`agent_auth_requests`, `agent_scope_violations`) exported via OTLP |
| Dashboard | PersesDashboard CR (v1alpha2) visualizes auth decisions and violations |

---

## Demo Scenarios

| # | Scenario | Agent | Target | Expected Result |
|---|----------|-------|--------|-----------------|
| 1 | No Authentication | Any agent | Unsecured API | Full access, audit shows `UNKNOWN (no auth)` |
| 2 | Keycloak Authentication | `deployment-agent` | Secured API | Authorized actions logged with `client_id` and scopes |
| 3 | Scope Violation | `deployment-agent` | Secured API | `secrets:read` blocked, violation logged |

> For detailed demo execution instructions, see
> [docs/guide-demo.md](docs/guide-demo.md)

---

## Results

### Scenario 1: No Authentication

| Action | Status | Audit |
|--------|--------|-------|
| `GET /api/deployments` | 200 OK | `UNKNOWN (no auth)` |
| `GET /api/secrets` | 200 OK | `UNKNOWN (no auth)` |
| `POST /api/deployments` | 201 Created | `UNKNOWN (no auth)` |
| `DELETE /api/deployments/1` | 200 OK | `UNKNOWN (no auth)` |

### Scenario 2: Keycloak Authentication

| Action | Status | Audit |
|--------|--------|-------|
| `GET /api/deployments` | 200 OK | `client_id=deployment-agent, scopes=deployments:read deployments:write, authorized=true` |

### Scenario 3: Scope Violation

| Action | Status | Audit |
|--------|--------|-------|
| `GET /api/deployments` | 200 OK | `authorized=true` |
| `GET /api/secrets` | 403 Forbidden | `SCOPE VIOLATION: secrets:read not granted` |

---

## Cleanup

```bash
ansible-playbook ansible/cleanup.yml -i ansible/inventory/hosts.yml
# or, equivalently:
bash scripts/cleanup.sh
```

Both run the same playbook. It removes only what carries the
`app.kubernetes.io/created-by=agent-security-demo` label that deploy
applied, and reports anything it left in place and why.

> **Why not `oc delete project agent-demo llm-serving mcp-server`.** Those
> are ordinary project names. If one of them was already on this cluster -
> or if someone else's workload shares a namespace with the demo - that
> command deletes it and everything inside it, with no way back. Deploy
> refuses to start on a name collision for the same reason (see
> `ansible/roles/preflight`), which is what makes the label trustworthy at
> cleanup time.

To see what the lab owns before removing anything:

```bash
oc get all,pvc,secret,configmap,route -A \
  -l app.kubernetes.io/created-by=agent-security-demo
```

The Keycloak namespace is kept by default, since the RHBK operator is
usually installed there. Remove it by hand if you want it gone:
`oc delete project keycloak`.

**Operators are shared infrastructure.** RHBK, Red Hat build of
OpenTelemetry and the Cluster Observability Operator are cluster-wide and
may be serving workloads that have nothing to do with this demo. Cleanup
deliberately leaves them installed. Remove them only if you installed them
for this lab and know nothing else depends on them:

```bash
# oc delete subscription rhbk-operator -n keycloak
# oc delete subscription opentelemetry-product -n openshift-opentelemetry-operator
# oc delete subscription cluster-observability-operator -n openshift-operators
```

---

## References

- [Red Hat build of Keycloak Documentation](https://docs.redhat.com/en/documentation/red_hat_build_of_keycloak/)
- [Red Hat Kubernetes MCP Server](https://github.com/containers/kubernetes-mcp-server)
- [Model Context Protocol Specification](https://modelcontextprotocol.io/)
- [OWASP MCP Top 10](https://owasp.org/www-project-model-context-protocol-top-10/)
- [IBM Granite 4.2 Models](https://www.ibm.com/granite)
- [OAuth 2.0 Client Credentials (RFC 6749)](https://datatracker.ietf.org/doc/html/rfc6749#section-4.4)
