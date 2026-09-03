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
│  │  │ + Granite 4.2 3B   │      │  │  │ MCP Server v0.0.65│      │    │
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
| Red Hat Kubernetes MCP Server | 0.0.65 | MCP tool server for K8s operations |
| Red Hat build of OpenTelemetry | 3.10 | Metrics collection (OTel Collector) |
| Red Hat build of Perses (COO) | 1.5 | Dashboard visualization |
| IBM Granite 4.2 3B | Q4_K_M | LLM for agent reasoning (via llama.cpp) |

---

## Prerequisites

- OpenShift 4.22 cluster with cluster-admin access
- `oc` CLI configured and logged in
- `helm` CLI installed (v3.x)
- HuggingFace token (for model download) - export as `$HF_TOKEN`
- Internet access from the cluster (for image pulls and model download)

```bash
# Quick check
oc version
helm version
echo $HF_TOKEN
oc whoami
```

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

# 5. Cleanup when done
ansible-playbook cleanup.yml -i inventory/hosts.yml
```

> **Note**: Before running, install 3 operators from OperatorHub:
> **Red Hat build of Keycloak**, **Red Hat build of OpenTelemetry**, and
> **Cluster Observability Operator (COO)**.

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
export KEYCLOAK_URL="https://$(oc get route keycloak -n keycloak -o jsonpath='{.spec.host}')"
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
helm install mcp-server oci://ghcr.io/red-hat-k8s-mcp/charts/kubernetes-mcp-server \
  --version 0.0.65 -n mcp-server \
  -f manifests/05-mcp-server-values.yaml
```

### 7. Deploy Monitoring Stack

```bash
oc apply -f manifests/06-monitoring.yaml
```

### 8. Verify All Components

```bash
bash scripts/verify.sh
```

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
│       └── monitoring/                # Deploy OTel + Perses + alerts
├── manifests/
│   ├── 01-namespaces.yaml             # Namespace definitions
│   ├── 02-keycloak.yaml               # RHBK Keycloak CR
│   ├── 03-target-api.yaml             # Target API deployments + routes
│   ├── 04-llm-server.yaml             # llama.cpp + Granite 4.2 3B
│   ├── 05-mcp-server-values.yaml      # Helm values for MCP Server
│   └── 06-monitoring.yaml             # OTel + Perses + PrometheusRule
├── scripts/
│   ├── setup-all.sh                   # Full automated setup (bash)
│   ├── setup-realm.sh                 # Keycloak realm configuration
│   ├── demo.sh                        # Demo runner (all scenarios)
│   ├── verify.sh                      # Verify all components
│   └── cleanup.sh                     # Teardown all resources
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
# Delete all lab resources
oc delete project agent-demo llm-serving mcp-server

# Keycloak (optional - preserves for other demos)
oc delete project keycloak

# Remove operators via OperatorHub UI or:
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
