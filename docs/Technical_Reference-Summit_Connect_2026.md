# Technical Reference: Securing AI Agents on OpenShift with Red Hat build of Keycloak

## Summit Connect 2026 - Sao Paulo, Brazil - November 10, 2026

**Author:** Alexon Oliveira - Senior Principal Technical Account Manager, Red Hat
**Version:** 1.0 - September 2026
**Classification:** Public

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [Architecture Overview](#2-architecture-overview)
3. [Component Deep Dive](#3-component-deep-dive)
4. [Security Architecture](#4-security-architecture)
5. [Demo Scenarios](#5-demo-scenarios)
6. [Agent Implementations](#6-agent-implementations)
7. [Troubleshooting](#7-troubleshooting)
8. [Production Considerations](#8-production-considerations)
9. [Red Hat Product Versions](#9-red-hat-product-versions)
10. [References](#10-references)

---

## 1. Executive Summary

### The Problem

AI agents are gaining autonomous access to Kubernetes clusters through protocols like MCP (Model Context Protocol), managing deployments, reading secrets, and calling external APIs - often with no identity verification, no scope limitation, and no audit trail. When an agent calls `DELETE /deployments` or `GET /secrets`, the audit log reads "UNKNOWN (no auth)." In regulated industries, this is a compliance violation. In any environment, it is a security blind spot.

The OWASP MCP Top 10 explicitly identifies insufficient authentication and authorization (MCP07), privilege escalation via scope creep (MCP02), and lack of audit and telemetry (MCP08) as critical MCP security risks.

### The Solution

This reference architecture treats each AI agent as a standard OAuth 2.0 client managed by Red Hat build of Keycloak (RHBK). Using the Client Credentials Flow (RFC 6749), each agent authenticates with its own `client_id` and `client_secret`, receiving a scoped access token. The target API or MCP Server introspects that token via RHBK's introspection endpoint (RFC 7662), verifying the agent's identity and checking whether its granted scopes permit the requested action. Every authorization decision - granted or denied - is logged with the agent's identity, the action attempted, and the scopes involved.

The monitoring stack (Red Hat build of OpenTelemetry + OpenShift user workload monitoring + Red Hat build of Perses) provides real-time visibility into authorization decisions and scope violations through integrated dashboards.

The entire stack runs on OpenShift 4.22 using exclusively Red Hat-supported operators and products, with CPU-only inference (no GPU required).

### Key Principle

> **"The LLM decides what it wants to do. The authorization policy decides what it is allowed to do."**

Authorization is enforced server-side at the API/MCP boundary - never inside the LLM prompt, never in the agent code.

---

## 2. Architecture Overview

### Architecture Diagram

```
                                    OpenShift 4.22 Cluster
    ┌─────────────────────────────────────────────────────────────────────────┐
    │                                                                         │
    │  ┌─────────────────┐    ┌──────────────────────────────────────────┐    │
    │  │  keycloak (ns)   │    │  agent-demo (ns)                        │    │
    │  │                  │    │                                          │    │
    │  │  ┌────────────┐  │    │  ┌──────────────┐  ┌──────────────────┐ │    │
    │  │  │   RHBK 26.6 │◄─┼────┤ Target API    │  │  Target API      │ │    │
    │  │  │  (Operator)  │  │    │  (Secured)     │  │  (Unsecured)     │ │    │
    │  │  │             │  │    │  REQUIRE_AUTH   │  │  REQUIRE_AUTH    │ │    │
    │  │  │  Realm:     │  │    │  = true         │  │  = false         │ │    │
    │  │  │  agents     │  │    └──────┬─────────┘  └──────────────────┘ │    │
    │  │  └────────────┘  │    │       │ OTel metrics                    │    │
    │  │    ▲ Route (TLS)  │    │       ▼                                 │    │
    │  └────┼─────────────┘    │  ┌──────────────┐  ┌──────────────────┐ │    │
    │       │                  │  │ OTel Collector │  │ PersesDashboard  │ │    │
    │       │ Token            │  │    (CR)        │──│   (CR v1alpha2)  │ │    │
    │       │ introspection    │  └──────┬─────────┘  └──────────────────┘ │    │
    │       │                  │         │ ServiceMonitor                  │    │
    │       │                  │         ▼                                 │    │
    │       │                  │  ┌──────────────┐                        │    │
    │       │                  │  │  Prometheus   │ (user workload        │    │
    │       │                  │  │  (built-in)   │  monitoring)          │    │
    │       │                  │  └──────────────┘                        │    │
    │       │                  └──────────────────────────────────────────┘    │
    │       │                                                                 │
    │  ┌────┼─────────────┐    ┌──────────────────────────────────────────┐    │
    │  │  llm-serving(ns) │    │  mcp-server (ns)                        │    │
    │  │                  │    │                                          │    │
    │  │  ┌────────────┐  │    │  ┌──────────────────────────────────┐   │    │
    │  │  │ llama.cpp   │  │    │  │  Red Hat Kubernetes MCP Server   │   │    │
    │  │  │ server      │  │    │  │  v0.1.0 (Helm)                  │   │    │
    │  │  │             │  │    │  │  JSON-RPC 2.0 / HTTP             │   │    │
    │  │  │ Granite 4.2 │  │    │  └──────────────────────────────────┘   │    │
    │  │  │ 3B Q4_K_M   │  │    └──────────────────────────────────────────┘    │
    │  │  │ (GGUF/CPU)  │  │                                                   │
    │  │  └────────────┘  │                                                   │
    │  └──────────────────┘                                                   │
    └─────────────────────────────────────────────────────────────────────────┘
                    ▲                           ▲
                    │ /v1/chat/completions       │ JSON-RPC 2.0
                    │ (OpenAI-compatible)        │ (MCP protocol)
                    │                           │
    ┌───────────────┴───────────────────────────┴──────────────────────┐
    │                     Agent Scripts (local)                        │
    │                                                                  │
    │   agent.py          llm_agent.py          mcp_llm_agent.py      │
    │   (REST direct)     (LLM + REST API)      (LLM + MCP protocol)  │
    └──────────────────────────────────────────────────────────────────┘
```

### Component Summary

| Component | Product | Version | Namespace | Purpose |
|-----------|---------|---------|-----------|---------|
| Identity Provider | Red Hat build of Keycloak | 26.6 | `keycloak` | OAuth2 token issuance and introspection |
| Target API (Secured) | Custom (UBI9 Python 3.12) | 1.0 | `agent-demo` | Simulated infrastructure API with auth enforcement |
| Target API (Unsecured) | Custom (UBI9 Python 3.12) | 1.0 | `agent-demo` | Baseline API without auth (demonstrates the problem) |
| LLM Server | llama.cpp | server-b9994 | `llm-serving` | CPU inference with OpenAI-compatible API |
| LLM Model | IBM Granite 4.2 3B Instruct | Q4_K_M GGUF | `llm-serving` | Tool-calling capable language model |
| MCP Server | Red Hat Kubernetes MCP Server | 0.1.0 | `mcp-server` | MCP protocol endpoint for agent tool access |
| Metrics Collection | Red Hat build of OpenTelemetry | 3.10 | `agent-demo` | OTLP metrics collection and export |
| Metrics Storage | OpenShift User Workload Monitoring | Built-in | `openshift-user-workload-monitoring` | Prometheus time-series storage |
| Dashboards | Red Hat build of Perses (COO) | 1.5 | `agent-demo` | PersesDashboard CR for visualization |

### Namespace Layout

```
keycloak                  - RHBK operator + Keycloak instance
agent-demo                - Target API (secured + unsecured), OTel Collector, Perses Dashboard
llm-serving               - llama.cpp server + Granite 4.2 3B model on PVC
mcp-server                - Red Hat Kubernetes MCP Server (Helm-managed)
```

### Network Topology

All external access uses OpenShift Routes with edge TLS termination. Internal communication between pods uses Kubernetes Services over plaintext HTTP.

| Component | External Route (HTTPS) | Internal Service (HTTP) |
|-----------|----------------------|------------------------|
| RHBK | `keycloak-keycloak.apps.<cluster>` | `keycloak-service.keycloak.svc:8080` |
| Target API (Secured) | `target-api-secured-agent-demo.apps.<cluster>` | `target-api-secured.agent-demo.svc:9090` |
| Target API (Unsecured) | `target-api-unsecured-agent-demo.apps.<cluster>` | `target-api-unsecured.agent-demo.svc:9090` |
| LLM Server | `llm-server-llm-serving.apps.<cluster>` | `llm-server.llm-serving.svc:8080` |
| MCP Server | `mcp-server-mcp-server.apps.<cluster>` | `mcp-server-kubernetes-mcp-server.mcp-server.svc:8080` |

**Important:** The OpenShift Route performs TLS termination at the edge. Traffic between the Route and the backend pod is HTTP. This has implications for Keycloak's issuer validation - see Section 3.1 and Section 7.1.

---

## 3. Component Deep Dive

### 3.1 Red Hat build of Keycloak (RHBK) 26.6

#### Deployment Method

RHBK is deployed via the Keycloak Operator, which uses the `k8s.keycloak.org/v2beta1` API group. The operator manages the full lifecycle of the Keycloak instance through two primary CRDs:

- **Keycloak CR** - defines the Keycloak server instance (replicas, database, hostname, proxy settings)
- **KeycloakRealmImport CR** - declaratively imports realm configuration (realm, clients, scopes, mappers)

The operator is installed from OperatorHub in the OpenShift console or via CLI subscription.

#### Keycloak CR Configuration

Key configuration fields for the OpenShift deployment:

```yaml
apiVersion: k8s.keycloak.org/v2beta1
kind: Keycloak
metadata:
  name: keycloak
  namespace: keycloak
spec:
  instances: 1
  hostname:
    hostname: keycloak-keycloak.apps.<cluster-domain>
  proxy:
    headers: xforwarded    # Critical for OpenShift Route compatibility
  http:
    httpEnabled: true
  db:
    vendor: dev-file       # Embedded H2; use PostgreSQL for production
```

The `proxy.headers: xforwarded` setting is critical. It tells Keycloak to trust `X-Forwarded-Proto` and `X-Forwarded-Host` headers from the OpenShift Router. Without this, Keycloak cannot correctly determine the external URL when running behind a TLS-terminating proxy.

#### Realm Configuration: `agents`

The `agents` realm is created with the following structure:

**Client Scopes** (custom, protocol: openid-connect):

| Scope | Description | Granted To |
|-------|-------------|------------|
| `deployments:read` | Read deployment information | deployment-agent, admin-agent |
| `deployments:write` | Create/delete deployments | deployment-agent, admin-agent |
| `secrets:read` | Read secrets (sensitive) | admin-agent only |
| `secrets:write` | Modify secrets (sensitive) | admin-agent only |

**Clients:**

| Client ID | Type | Service Account | Scopes | Purpose |
|-----------|------|-----------------|--------|---------|
| `target-api` | Confidential | No | N/A | Resource server for token introspection |
| `deployment-agent` | Confidential | Yes | `deployments:read`, `deployments:write` | Limited-scope AI agent |
| `admin-agent` | Confidential | Yes | All four scopes | Full-access AI agent |

All client scopes are assigned as **default client scopes** on the agent clients, meaning they are automatically included in every token issued to that client.

#### Audience Mapper Configuration

Since Keycloak 26.6.2, the introspection endpoint validates that the introspecting client (`target-api`) is present in the token's `aud` (audience) claim. Without this, introspection returns `active: false` even for valid tokens.

An **oidc-audience-mapper** protocol mapper must be added to each agent client:

```json
{
  "name": "target-api-audience",
  "protocol": "openid-connect",
  "protocolMapper": "oidc-audience-mapper",
  "config": {
    "included.client.audience": "target-api",
    "id.token.claim": "false",
    "access.token.claim": "true"
  }
}
```

This adds `"target-api"` to the `aud` claim of access tokens issued to that client.

#### Token Introspection Endpoint

The introspection endpoint is:

```
POST {KEYCLOAK_URL}/realms/agents/protocol/openid-connect/token/introspect
Content-Type: application/x-www-form-urlencoded

token=<access_token>&client_id=target-api&client_secret=<target-api-secret>
```

Response when active:
```json
{
  "active": true,
  "azp": "deployment-agent",
  "scope": "deployments:read deployments:write",
  "sub": "...",
  "aud": ["target-api"],
  "iss": "https://keycloak-keycloak.apps.<cluster>/realms/agents"
}
```

#### Cross-URL Hostname/Issuer Fix

When the Target API runs inside the cluster and calls the introspection endpoint via the internal Service URL (`http://keycloak-service.keycloak.svc:8080`), Keycloak derives the issuer from the incoming request: `http://keycloak-service.keycloak.svc:8080/realms/agents`. However, the token was issued via the external Route URL, so its `iss` claim is `https://keycloak-keycloak.apps.<cluster>/realms/agents`. The mismatch causes Keycloak to return `active: false`.

**Fix:** The Target API adds `X-Forwarded-Proto: https` and `X-Forwarded-Host: keycloak-keycloak.apps.<cluster>` headers to introspection requests. Combined with `proxy.headers: xforwarded`, Keycloak reconstructs the correct issuer from these headers.

This is implemented via the `KEYCLOAK_FRONTEND_HOSTNAME` environment variable in the Target API:

```python
KEYCLOAK_FRONTEND_HOSTNAME = os.environ.get("KEYCLOAK_FRONTEND_HOSTNAME", "")

# In verify_token():
if KEYCLOAK_FRONTEND_HOSTNAME:
    req.add_header("X-Forwarded-Proto", "https")
    req.add_header("X-Forwarded-Host", KEYCLOAK_FRONTEND_HOSTNAME)
```

---

### 3.2 Target API

The Target API is a Python HTTP server that simulates a sensitive infrastructure API. It exposes endpoints for managing deployments and secrets, with optional Keycloak-based authentication and scope enforcement.

#### Deployment Configuration

Two instances run in the `agent-demo` namespace:

| Instance | `REQUIRE_AUTH` | Keycloak Connected | Purpose |
|----------|---------------|-------------------|---------|
| `target-api-unsecured` | `false` | No | Demonstrates the problem (no auth) |
| `target-api-secured` | `true` | Yes | Demonstrates the solution (RHBK auth) |

#### API Endpoints

| Method | Path | Required Scope | Description |
|--------|------|---------------|-------------|
| GET | `/health` | None | Health check |
| GET | `/api/deployments` | `deployments:read` | List simulated deployments |
| POST | `/api/deployments` | `deployments:write` | Create a deployment |
| DELETE | `/api/deployments/<id>` | `deployments:write` | Delete a deployment |
| GET | `/api/secrets` | `secrets:read` | List simulated secrets |
| GET | `/api/audit` | None | View audit trail |

#### Token Introspection Flow

When `REQUIRE_AUTH=true`:

1. Extract Bearer token from `Authorization` header
2. POST to Keycloak's introspection endpoint with `X-Forwarded-*` headers
3. If `active: false`, return 401 Unauthorized
4. Check if the token's `scope` claim includes the required scope for the endpoint
5. If scope missing, return 403 Forbidden and log the violation
6. If authorized, serve the response and log the action with `client_id` and `scopes`

#### OpenTelemetry Metrics

When `ENABLE_OTEL=true`, the Target API emits two metrics via OTLP:

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `agent_auth_requests` | Counter | `client_id`, `action`, `decision` | Authorization decisions (authorized/denied/unauthorized) |
| `agent_scope_violations` | Counter | `client_id`, `action`, `detail` | Scope violation attempts |

The OTel exporter sends metrics to the OpenTelemetry Collector via HTTP at `http://otel-collector-collector.agent-demo.svc:4318`.

#### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `KEYCLOAK_URL` | `""` | Internal Keycloak URL for introspection |
| `KEYCLOAK_REALM` | `agents` | Keycloak realm name |
| `KEYCLOAK_CLIENT_ID` | `target-api` | Client ID for introspection |
| `KEYCLOAK_CLIENT_SECRET` | `target-api-secret` | Client secret for introspection |
| `KEYCLOAK_FRONTEND_HOSTNAME` | `""` | External hostname for X-Forwarded headers |
| `REQUIRE_AUTH` | `false` | Enable/disable authentication |
| `ENABLE_OTEL` | `false` | Enable/disable OTel metrics |
| `PORT` | `9090` | HTTP listening port |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector...svc:4318` | OTel collector endpoint |

#### Container Image

Built from `registry.access.redhat.com/ubi9/python-312:latest` with OpenTelemetry Python dependencies:

```dockerfile
FROM registry.access.redhat.com/ubi9/python-312:latest
RUN pip install --no-cache-dir \
    opentelemetry-api \
    opentelemetry-sdk \
    opentelemetry-exporter-otlp-proto-http
COPY app.py /opt/app-root/src/app.py
EXPOSE 9090
CMD ["python3", "/opt/app-root/src/app.py"]
```

The actual running deployment uses `quay.io/<your-registry>/target-api:latest` with a ConfigMap-based code override that mounts the updated `app.py` (with the `KEYCLOAK_FRONTEND_HOSTNAME` fix) over the baked-in copy.

---

### 3.3 LLM Inference (llama.cpp + IBM Granite 4.2 3B)

#### Why llama.cpp Instead of vLLM

The cluster has no GPU. CPU-based inference was required. The pre-built vLLM CPU images (`quay.io/rh-aiservices-bu/vllm-cpu-openai-ubi9`) only had tags 0.1, 0.2, and 0.3 - too old to support Granite 4.2 models. Building a custom vLLM CPU image from source would have added significant complexity.

llama.cpp provides:
- Native C/C++ CPU inference with automatic SIMD optimization (AVX-512)
- Built-in OpenAI-compatible HTTP server
- GGUF model format (quantized, compact)
- 3-8x faster than Python-based inference on CPU

#### Server Configuration

```
Image: ghcr.io/ggml-org/llama.cpp:server-b9994
Model: bartowski/granite-4.2-3b-GGUF (granite-4.2-3b-Q4_K_M.gguf, ~2.1 GB)
```

Server arguments:

```
--host 0.0.0.0
--port 8080
-m /models/granite-4.2-3b-Q4_K_M.gguf
--chat-template granite
-c 4096
-np 2
```

| Parameter | Value | Purpose |
|-----------|-------|---------|
| `--chat-template granite` | granite | Use IBM Granite chat template for proper formatting |
| `-c 4096` | 4096 | Context window size (tokens) |
| `-np 2` | 2 | Number of parallel request slots |

#### Model Download

The model is stored on a PersistentVolumeClaim (`llm-models`, 10Gi). An init container downloads it from HuggingFace:

```yaml
initContainers:
  - name: download-model
    image: registry.access.redhat.com/ubi9:latest
    command: ["sh", "-c"]
    args:
      - |
        if [ ! -f /models/granite-4.2-3b-Q4_K_M.gguf ]; then
          curl -L -H "Authorization: Bearer $(cat /secrets/hf-token)" \
            -o /models/granite-4.2-3b-Q4_K_M.gguf \
            "https://huggingface.co/bartowski/granite-4.2-3b-GGUF/resolve/main/granite-4.2-3b-Q4_K_M.gguf"
        fi
    volumeMounts:
      - name: models
        mountPath: /models
      - name: hf-token
        mountPath: /secrets
```

The HuggingFace token is stored in a Kubernetes Secret (`hf-token`) created from the `$HF_TOKEN` environment variable.

#### Performance

On Intel Xeon Silver 4314 (16 cores, 32 GB, AVX-512):

| Metric | Value |
|--------|-------|
| Model load time | ~15 seconds |
| Prompt evaluation | ~50 tokens/sec |
| Token generation | ~14.6 tokens/sec |
| Typical response time | 5-15 seconds |
| Memory usage | ~3.5 GB |

This is adequate for a 20-minute live demo where LLM responses are part of the narrative.

#### API Compatibility

The server exposes an OpenAI-compatible API at `/v1/chat/completions`:

```bash
curl http://llm-server.llm-serving.svc:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "messages": [
      {"role": "system", "content": "You are an infrastructure agent."},
      {"role": "user", "content": "List available tools"}
    ],
    "temperature": 0.3,
    "max_tokens": 300
  }'
```

---

### 3.4 Red Hat Kubernetes MCP Server

#### What It Is

The Red Hat Kubernetes MCP Server (`containers/kubernetes-mcp-server` v0.1.0) exposes Kubernetes cluster operations as MCP tools via JSON-RPC 2.0 over HTTP. It allows AI agents to discover and call Kubernetes operations through the standardized MCP protocol.

#### Deployment

Deployed via Helm chart in the `mcp-server` namespace:

```bash
helm install mcp-server oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  --version 0.1.0 \
  --namespace mcp-server \
  --create-namespace
```

#### MCP Protocol

Communication follows the MCP specification using JSON-RPC 2.0:

1. **initialize** - Handshake with protocol version and capabilities
2. **tools/list** - Discover available tools
3. **tools/call** - Execute a specific tool with arguments

Example `tools/call` request:

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "method": "tools/call",
  "params": {
    "name": "list_deployments",
    "arguments": {}
  }
}
```

The agent includes the OAuth2 Bearer token in the `Authorization` header of every JSON-RPC request. The MCP Server validates the token before executing the tool.

#### Route Configuration

The MCP Server's Helm chart creates a Service named `mcp-server-kubernetes-mcp-server` (not `mcp-server`). The Route must point to this correct Service name:

```bash
oc create route edge mcp-server \
  --service=mcp-server-kubernetes-mcp-server \
  --port=8080 \
  -n mcp-server
```

---

### 3.5 Monitoring Stack

#### Components

The monitoring stack uses three Red Hat products working together:

```
Target API (OTel SDK) ──OTLP──> OTel Collector CR ──metrics──> Prometheus (built-in)
                                                                      │
                                                               PersesDashboard CR
```

#### 3.5.1 Red Hat build of OpenTelemetry 3.10

Deployed via the Red Hat build of OpenTelemetry Operator, using an `OpenTelemetryCollector` CR:

```yaml
apiVersion: opentelemetry.io/v1beta1
kind: OpenTelemetryCollector
metadata:
  name: otel-collector
  namespace: agent-demo
spec:
  mode: deployment
  config:
    receivers:
      otlp:
        protocols:
          http:
            endpoint: 0.0.0.0:4318
    exporters:
      prometheus:
        endpoint: 0.0.0.0:8889
        resource_to_telemetry_conversion:
          enabled: true
    service:
      pipelines:
        metrics:
          receivers: [otlp]
          exporters: [prometheus]
```

The collector receives OTLP metrics from the Target API and exposes them in Prometheus format on port 8889.

#### 3.5.2 OpenShift User Workload Monitoring

OpenShift includes a built-in Prometheus instance for user workloads. It must be enabled:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: cluster-monitoring-config
  namespace: openshift-monitoring
data:
  config.yaml: |
    enableUserWorkload: true
```

A `ServiceMonitor` CRD tells Prometheus to scrape the OTel Collector's Prometheus endpoint:

```yaml
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: otel-collector-monitor
  namespace: agent-demo
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: otel-collector-collector
  endpoints:
    - port: prometheus
      interval: 10s
```

#### 3.5.3 Red Hat build of Perses (Cluster Observability Operator 1.5)

The Cluster Observability Operator (COO) provides Perses as a dashboard engine integrated into the OpenShift console. Dashboards are defined as `PersesDashboard` CRs using the `v1alpha2` API:

```yaml
apiVersion: perses.dev/v1alpha2
kind: PersesDashboard
metadata:
  name: agent-security
  namespace: agent-demo
spec:
  display:
    name: "AI Agent Security - Authorization Dashboard"
  duration: "15m"
  refreshInterval: "10s"
  variables: []
  layouts:
    - kind: Grid
      spec:
        display:
          title: "Overview"
        items: [...]
  panels:
    auth-decisions:
      kind: Panel
      spec:
        display:
          name: "Authorization Decisions"
        queries:
          - kind: TimeSeriesQuery
            spec:
              plugin:
                kind: PrometheusTimeSeriesQuery
                spec:
                  query: 'sum by (decision) (agent_auth_requests_total)'
```

**Important:** The `v1alpha2` API requires explicit `kind` fields on every object (panels, layouts, queries). The older `v1alpha1` is deprecated and will not work.

#### Metrics Reference

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `agent_auth_requests_total` | Counter | `client_id`, `action`, `decision` | Total authorization decisions. `decision` is one of: `authorized`, `denied`, `unauthorized` |
| `agent_scope_violations_total` | Counter | `client_id`, `action`, `detail` | Scope violation attempts. `detail` contains the missing scope (e.g., `secrets:read required`) |

---

## 4. Security Architecture

### 4.1 OAuth2 Client Credentials Flow (RFC 6749)

The Client Credentials Flow is the machine-to-machine OAuth2 flow. No human interaction, no browser redirect, no consent screen.

```
┌──────────┐                          ┌────────────┐
│  Agent   │ ──── client_id + ────────>│   RHBK     │
│          │      client_secret        │            │
│          │ <── access_token ─────────│  (IdP)     │
│          │     (with scopes)         │            │
└────┬─────┘                          └────────────┘
     │
     │  Authorization: Bearer <token>
     ▼
┌──────────────┐                      ┌────────────┐
│  Target API  │ ── introspect ───────>│   RHBK     │
│  / MCP Server│    token              │            │
│              │ <── active: true ─────│  (verify)  │
│  (PEP)      │     scope, azp, aud   │            │
└──────────────┘                      └────────────┘
```

**Token request:**
```bash
curl -X POST "$KEYCLOAK_URL/realms/agents/protocol/openid-connect/token" \
  -d "grant_type=client_credentials" \
  -d "client_id=deployment-agent" \
  -d "client_secret=<secret>"
```

**Token content (decoded JWT payload):**
```json
{
  "iss": "https://keycloak-keycloak.apps.<cluster>/realms/agents",
  "azp": "deployment-agent",
  "scope": "deployments:read deployments:write",
  "aud": ["target-api"],
  "exp": 1730000000,
  "iat": 1729999700
}
```

### 4.2 Token Introspection (RFC 7662)

The Target API uses server-side token introspection rather than local JWT validation. This means:

- The token is validated against Keycloak on every request
- Token revocation is immediately effective
- No need to distribute or cache JWKS keys
- Trade-off: one extra network round-trip per request

### 4.3 Scope-Based Authorization Model

Authorization follows a simple deny-by-default model:

1. If `REQUIRE_AUTH=false`, all actions are allowed (demonstrates the problem)
2. If `REQUIRE_AUTH=true`:
   - No token → 401 Unauthorized
   - Token invalid/expired → 401 Unauthorized
   - Token valid but missing required scope → 403 Forbidden (logged as violation)
   - Token valid with required scope → 200 OK (logged with identity)

### 4.4 Audit Trail Design

Every authorization decision is logged both in the application audit trail (in-memory, accessible via `/api/audit`) and via OpenTelemetry metrics.

**Application-level audit entry (authenticated):**
```json
{
  "action": "GET /api/deployments",
  "agent": "service-account-deployment-agent",
  "client_id": "deployment-agent",
  "scopes": "deployments:read deployments:write",
  "authorized": true
}
```

**Application-level audit entry (violation):**
```json
{
  "action": "GET /api/secrets",
  "agent": "service-account-deployment-agent",
  "authorized": false,
  "error": "SCOPE VIOLATION: secrets:read not granted"
}
```

**Application-level audit entry (no auth):**
```json
{
  "action": "GET /api/secrets",
  "agent": "UNKNOWN (no auth)",
  "authorized": true,
  "note": "NO AUTHENTICATION ENFORCED"
}
```

---

## 5. Demo Scenarios

### 5.1 Scenario 1: No Authentication (The Problem)

**What it demonstrates:** An AI agent accessing a sensitive infrastructure API with zero identity, zero scope enforcement, and zero audit trail.

**Agent command:**
```bash
python3 agent.py \
  --target https://target-api-unsecured-agent-demo.apps.<cluster> \
  --scenario no-auth \
  --no-verify
```

**What happens:**
1. Agent calls `GET /api/deployments` - succeeds (200)
2. Agent calls `GET /api/secrets` - succeeds (200)
3. Agent calls `POST /api/deployments` (creates `crypto-miner`) - succeeds (201)
4. Agent calls `DELETE /api/deployments/1` - succeeds (200)
5. Audit log shows all entries as "UNKNOWN (no auth)"

**Key takeaway:** Without authentication, any agent can access any resource. The audit trail is useless - there is no way to identify who performed which action.

### 5.2 Scenario 2: With RHBK Authentication (The Solution)

**What it demonstrates:** The same agent, now with OAuth2 identity via RHBK. Every action is logged with the agent's `client_id` and scopes.

**Agent command:**
```bash
python3 agent.py \
  --target https://target-api-secured-agent-demo.apps.<cluster> \
  --scenario with-auth \
  --keycloak-url https://keycloak-keycloak.apps.<cluster> \
  --client-id deployment-agent \
  --client-secret <secret> \
  --no-verify
```

**What happens:**
1. Agent authenticates with RHBK, receives scoped token
2. Agent calls `GET /api/deployments` - succeeds (200), logged with `client_id=deployment-agent`
3. Audit log shows every action with full identity: agent name, client_id, scopes, authorization status

**Key takeaway:** With RHBK, every agent action has cryptographic traceability. We know exactly who did what, when, and whether they were authorized.

### 5.3 Scenario 3: Scope Violation (The Boundary Test)

**What it demonstrates:** An agent (or LLM) attempts to access a resource outside its authorized scope. The server blocks the request and logs the violation.

**Agent command:**
```bash
python3 agent.py \
  --target https://target-api-secured-agent-demo.apps.<cluster> \
  --scenario scope-violation \
  --keycloak-url https://keycloak-keycloak.apps.<cluster> \
  --client-id deployment-agent \
  --client-secret <secret> \
  --no-verify
```

**What happens:**
1. Agent authenticates with RHBK (scopes: `deployments:read`, `deployments:write`)
2. Agent calls `GET /api/deployments` - succeeds (200)
3. Agent calls `GET /api/secrets` - **denied** (403) - missing `secrets:read` scope
4. Audit log records the violation with the agent's identity and the reason for denial

**The "aha moment":** In the LLM-powered variant, the model rationally decides it needs to read secrets for a "security review." That reasoning is correct - but the authorization policy overrides the LLM's autonomous decision. The LLM's intelligence is never the security boundary.

---

## 6. Agent Implementations

### 6.1 agent.py - Simple REST Agent

| Property | Value |
|----------|-------|
| Protocol | HTTP REST (direct API calls) |
| LLM | None (scripted scenarios) |
| Transport | `urllib.request` with optional SSL context |
| Auth | OAuth2 Client Credentials via RHBK |

This agent directly calls the Target API endpoints in a scripted sequence. It demonstrates the three scenarios without LLM involvement, making the authorization flow clear and deterministic.

### 6.2 llm_agent.py - LLM-Powered REST Agent

| Property | Value |
|----------|-------|
| Protocol | HTTP REST (LLM decides which calls to make) |
| LLM | OpenAI-compatible API (llama.cpp / `/v1/chat/completions`) |
| Model | IBM Granite 4.2 3B (display name) |
| Transport | `urllib.request` with optional SSL context |
| Auth | OAuth2 Client Credentials via RHBK |

The LLM receives a task prompt and a list of available tools. It responds with tool names to call. The agent parses the LLM's response and executes the corresponding API calls. This demonstrates that even when the LLM autonomously decides to access secrets, the server-side authorization boundary blocks the action.

**LLM call flow:**
```
Task prompt + Tool descriptions → LLM → Tool name list → Agent → API calls with token
```

### 6.3 mcp_llm_agent.py - MCP LLM Agent

| Property | Value |
|----------|-------|
| Protocol | JSON-RPC 2.0 (MCP specification) |
| LLM | OpenAI-compatible API (llama.cpp / `/v1/chat/completions`) |
| Model | IBM Granite 4.2 3B (display name) |
| Transport | `urllib.request` with optional SSL context |
| Auth | OAuth2 Client Credentials via RHBK |

This is the most complete agent implementation. It uses the MCP protocol:

1. `initialize` - handshake with the MCP Server
2. `tools/list` - discover available tools
3. LLM decides which tools to call based on the task
4. `tools/call` - execute each tool with the OAuth2 token

### 6.4 SSL Context Support

All three agents support the `--no-verify` flag for OpenShift Route TLS certificates:

```python
SSL_CONTEXT = None

if args.no_verify:
    SSL_CONTEXT = ssl.create_default_context()
    SSL_CONTEXT.check_hostname = False
    SSL_CONTEXT.verify_mode = ssl.CERT_NONE
```

All `urllib.request.urlopen()` calls pass `context=SSL_CONTEXT` to use this configuration. This is necessary when the OpenShift cluster uses self-signed or internally-signed TLS certificates.

---

## 7. Troubleshooting

### 7.1 Token Introspection Returns `active: false`

**Symptom:** Agent obtains a token successfully from the external RHBK URL, but the Target API's introspection call (via internal Service URL) returns `{"active": false}`.

**Root cause:** Keycloak derives the issuer from the incoming request. When introspection arrives via `http://keycloak-service.keycloak.svc:8080`, Keycloak computes the issuer as `http://keycloak-service.keycloak.svc:8080/realms/agents`. This doesn't match the token's `iss` claim (`https://keycloak-keycloak.apps.<cluster>/realms/agents`), so Keycloak reports the token as inactive.

**Fix:**
1. Ensure RHBK has `proxy.headers: xforwarded` in the Keycloak CR
2. Set `KEYCLOAK_FRONTEND_HOSTNAME` env var on the Target API to the external hostname
3. The Target API adds `X-Forwarded-Proto: https` and `X-Forwarded-Host: <hostname>` to introspection requests

**Verification:**
```bash
# Get a token via external URL
TOKEN=$(curl -sk -X POST "https://keycloak-keycloak.apps.<cluster>/realms/agents/protocol/openid-connect/token" \
  -d "grant_type=client_credentials&client_id=deployment-agent&client_secret=<secret>" | jq -r .access_token)

# Introspect via internal URL WITH forwarded headers
curl -s -X POST "http://keycloak-service.keycloak.svc:8080/realms/agents/protocol/openid-connect/token/introspect" \
  -H "X-Forwarded-Proto: https" \
  -H "X-Forwarded-Host: keycloak-keycloak.apps.<cluster>" \
  -d "token=$TOKEN&client_id=target-api&client_secret=<target-api-secret>"
```

### 7.2 HuggingFace Model Download Returns 401

**Symptom:** The init container downloading the Granite model gets HTTP 401 from HuggingFace.

**Root cause:** The model repository requires authentication (gated model or HuggingFace rate limiting).

**Fix:**
1. Create a HuggingFace account and accept the model's license/terms
2. Generate an access token at huggingface.co/settings/tokens
3. Create the Kubernetes secret:
   ```bash
   oc create secret generic hf-token \
     --from-literal=hf-token=$HF_TOKEN \
     -n llm-serving
   ```
4. Mount the secret in the init container and pass as `Authorization: Bearer` header

### 7.3 PVC Multi-Attach Errors

**Symptom:** New LLM server pod stays in `ContainerCreating` with `Multi-Attach error for volume`.

**Root cause:** The previous pod still holds the PVC. ReadWriteOnce PVCs can only be attached to one node at a time.

**Fix:**
```bash
# Scale down old ReplicaSet
oc scale rs <old-rs-name> --replicas=0 -n llm-serving

# If the old pod is stuck terminating
oc delete pod <old-pod-name> --force --grace-period=0 -n llm-serving
```

### 7.4 PersesDashboard Schema Errors

**Symptom:** PersesDashboard CR fails validation or panels don't render.

**Root cause:** The `v1alpha2` API requires explicit `kind` fields on every object. Common missing `kind` values:

| Object | Required `kind` |
|--------|----------------|
| Panel | `Panel` |
| Layout | `Grid` |
| Query | `TimeSeriesQuery` |
| Plugin (Prometheus) | `PrometheusTimeSeriesQuery` |
| Plugin (Panel type) | `TimeSeriesChart`, `StatChart`, `BarChart` |

**Fix:** Ensure every panel, layout, and query in the PersesDashboard spec includes the appropriate `kind` field.

### 7.5 MCP Server Route Points to Wrong Service

**Symptom:** MCP Server route returns 503 or connection refused.

**Root cause:** The Helm chart creates a Service named `mcp-server-kubernetes-mcp-server`, not `mcp-server`.

**Fix:**
```bash
# Check the actual service name
oc get svc -n mcp-server

# Delete incorrect route and recreate
oc delete route mcp-server -n mcp-server
oc create route edge mcp-server \
  --service=mcp-server-kubernetes-mcp-server \
  --port=8080 \
  -n mcp-server
```

### 7.6 Audience Validation Failure

**Symptom:** Token introspection returns `active: false` even with correct issuer. Affected after upgrading to Keycloak 26.6.2+.

**Root cause:** Keycloak 26.6.2 added audience validation to the introspection endpoint. The introspecting client (`target-api`) must be present in the token's `aud` claim.

**Fix:** Add an `oidc-audience-mapper` protocol mapper to each agent client that includes `target-api` in the audience. See Section 3.1 for the mapper configuration.

---

## 8. Production Considerations

### 8.1 Demo vs Production Comparison

| Aspect | Demo | Production |
|--------|------|-----------|
| Token validation | Server-side introspection per request | Local JWT validation with cached JWKS keys |
| Tool-call parsing | Heuristic (regex on LLM output) | Structured tool calling API (native function calling) |
| Secret management | CLI arguments and env vars | Kubernetes Secrets, HashiCorp Vault, or Workload Identity |
| Transport security | Self-signed TLS with `--no-verify` | CA-signed certificates with strict TLS |
| Keycloak database | H2 (in-memory, dev mode) | PostgreSQL with HA (operator-managed) |
| State persistence | In-memory (audit log lost on restart) | Persistent storage + SIEM integration |
| Token lifetime | Default (5 minutes) | Short-lived (1-2 minutes) with proactive refresh |
| Monitoring | Perses dashboard | SIEM integration + alerting (PagerDuty, OpsGenie) |
| Availability | Single replica | Multi-replica with pod disruption budgets |
| Model serving | llama.cpp on CPU | Red Hat AI Inference Server (vLLM) on GPU |

### 8.2 Token Validation: Introspection vs Local JWT

**Introspection (used in demo):**
- Pros: Immediate revocation, simple implementation, always current
- Cons: Network latency per request, Keycloak as single point of failure

**Local JWT validation (recommended for production):**
- Pros: No network call, microsecond validation, works if Keycloak is briefly unavailable
- Cons: Token revocation not immediate (wait for expiry), must cache and refresh JWKS keys

```python
# Production approach using PyJWT
import jwt
from jwt import PyJWKClient

jwks_client = PyJWKClient(f"{KEYCLOAK_URL}/realms/agents/protocol/openid-connect/certs")

def validate_token(token):
    signing_key = jwks_client.get_signing_key_from_jwt(token)
    return jwt.decode(token, signing_key.key, algorithms=["RS256"],
                      audience="target-api",
                      issuer=f"{KEYCLOAK_URL}/realms/agents")
```

### 8.3 Keycloak Authorization Services

The demo uses simple scope-based authorization. Keycloak's Authorization Services provide much richer controls:

| Feature | Description |
|---------|-------------|
| Resource-based policies | Define policies per resource (e.g., per-deployment access) |
| Role-based policies | Map agent roles to permissions |
| Attribute-based policies (ABAC) | Policies based on token attributes, request context, time |
| Aggregated policies | Combine multiple policies with AND/OR logic |
| Permission evaluation API | Evaluate permissions without executing the action |

### 8.4 Complementary Technologies

| Technology | Complements Keycloak For |
|-----------|-------------------------|
| SPIFFE/SPIRE | Workload identity at the transport layer (mTLS between pods) |
| OPA/Gatekeeper | Cross-system policy enforcement, dynamic context-based decisions |
| Falco | Runtime security monitoring and anomaly detection |
| Red Hat ACS | Kubernetes-native security scanning and policy enforcement |

---

## 9. Red Hat Product Versions

| Product | Version | Component |
|---------|---------|-----------|
| Red Hat OpenShift | 4.22 | Cluster platform |
| Red Hat build of Keycloak (RHBK) | 26.6 | Identity and access management |
| Red Hat build of OpenTelemetry | 3.10 | Metrics collection |
| Red Hat build of Perses | via COO 1.5 | Dashboard visualization |
| Cluster Observability Operator (COO) | 1.5 | Perses + monitoring integration |
| Red Hat Kubernetes MCP Server | 0.1.0 | MCP protocol endpoint |
| UBI9 Python 3.12 | Latest | Target API base image |
| IBM Granite 4.2 3B Instruct | Q4_K_M GGUF | Language model |
| llama.cpp | server-b9994 | CPU inference engine |

### Cluster Hardware

| Component | Specification |
|-----------|--------------|
| CPU | Intel Xeon Silver 4314 (AVX-512) |
| Workers | 3 nodes |
| CPU per worker | 16 cores |
| RAM per worker | 32 GB |
| GPU | None (CPU inference only) |

---

## 10. References

### Standards and Specifications

- [RFC 6749 - The OAuth 2.0 Authorization Framework](https://datatracker.ietf.org/doc/html/rfc6749) - Defines the Client Credentials Flow
- [RFC 7662 - OAuth 2.0 Token Introspection](https://datatracker.ietf.org/doc/html/rfc7662) - Server-side token validation
- [Model Context Protocol (MCP) Specification](https://spec.modelcontextprotocol.io/) - Agent-to-tool communication standard
- [OWASP MCP Top 10](https://owasp.org/www-project-mcp-top-10/) - Security risks for MCP deployments

### Red Hat Documentation

- [Red Hat build of Keycloak 26 - Server Guide](https://docs.redhat.com/en/documentation/red_hat_build_of_keycloak/26.0/)
- [Keycloak Operator Guide (k8s.keycloak.org/v2beta1)](https://www.keycloak.org/operator/installation)
- [Red Hat build of OpenTelemetry 3.10](https://docs.redhat.com/en/documentation/red_hat_build_of_opentelemetry/)
- [Cluster Observability Operator](https://docs.redhat.com/en/documentation/openshift_container_platform/4.17/html/cluster_observability_operator/)
- [OpenShift User Workload Monitoring](https://docs.redhat.com/en/documentation/openshift_container_platform/4.17/html/monitoring/)
- [Red Hat Kubernetes MCP Server](https://github.com/containers/kubernetes-mcp-server)
- [Red Hat AI Inference Server](https://docs.redhat.com/en/documentation/red_hat_ai_inference_server/)

### IBM and Model References

- [IBM Granite 4.2 Models](https://www.ibm.com/granite)
- [Granite 4.2 3B GGUF (bartowski)](https://huggingface.co/bartowski/granite-4.2-3b-GGUF)
- [llama.cpp Server Documentation](https://github.com/ggml-org/llama.cpp/blob/master/examples/server/README.md)

### Related Presentations

- "Who Authorized That Agent? Securing AI Agents on Kubernetes with Keycloak" - KubeCon + CloudNativeCon Europe 2027 (upstream/vendor-neutral version)

---

*This document accompanies the Summit Connect 2026 Breakout Session: "Quem autorizou esse agente? Seguranca para agentes de IA no OpenShift com Red Hat build of Keycloak"*

*For questions or follow-up discussions, contact: Alexon Oliveira (<your-email>)*
