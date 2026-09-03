# Demo Quick Reference Card

## Summit Connect 2026 - Quem autorizou esse agente?

### Cluster Access

```bash
oc login https://api.example.alolivei.tamlab.rdu2.redhat.com:6443
```

### Key URLs

| Component | URL |
|---|---|
| **RHBK Admin** | `https://keycloak-keycloak.apps.example.alolivei.tamlab.rdu2.redhat.com/admin` |
| **Target API (unsecured)** | `https://target-api-unsecured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com` |
| **Target API (secured)** | `https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com` |
| **LLM Server** | `https://llm-server-llm-serving.apps.example.alolivei.tamlab.rdu2.redhat.com` |
| **MCP Server** | `https://mcp-server-mcp-server.apps.example.alolivei.tamlab.rdu2.redhat.com` |
| **Perses Dashboard** | OpenShift Console -> Observe -> Dashboards -> agent-security |

### Credentials

| Client | ID | Secret | Scopes |
|---|---|---|---|
| deployment-agent | `deployment-agent` | `deployment-agent-secret` | deployments:read, deployments:write |
| admin-agent | `admin-agent` | `admin-agent-secret` | deployments:read/write, secrets:read/write |
| target-api | `target-api` | `target-api-secret` | (resource server) |

### Pre-Demo Checklist

```bash
# Verify all pods are running
bash lab/scripts/verify.sh

# Quick health checks
curl -sk https://target-api-unsecured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com/health
curl -sk https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com/health
curl -sk https://llm-server-llm-serving.apps.example.alolivei.tamlab.rdu2.redhat.com/health
```

### Demo Commands

**Scenario 1: No Auth (The Problem)**
```bash
python3 lab/agent/agent.py \
  --target https://target-api-unsecured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --scenario no-auth --no-verify
```

**Scenario 2: With RHBK Auth (The Solution)**
```bash
python3 lab/agent/llm_agent.py \
  --target https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --scenario with-auth \
  --keycloak-url https://keycloak-keycloak.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret \
  --no-verify
```

**Scenario 3: Scope Violation (The Boundary)**
```bash
python3 lab/agent/llm_agent.py \
  --target https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --scenario scope-violation \
  --keycloak-url https://keycloak-keycloak.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret \
  --no-verify
```

**Run all 3 interactively:**
```bash
bash lab/scripts/demo.sh --llm
```

### Key Talking Points Per Scenario

| Scenario | What to Highlight |
|---|---|
| **1. No Auth** | Audit log shows "UNKNOWN (no auth)" - no identity, no limits |
| **2. With Auth** | Audit log now shows client_id, scopes, authorized=true |
| **3. Scope Violation** | LLM rationally decided to read secrets, but RHBK scope policy blocked it |

### The Golden Rule

> "The LLM decides what it wants to do. The authorization policy decides what it is allowed to do."

### Emergency Fallback

If LLM is slow or down, use the simple agent (no LLM needed):
```bash
python3 lab/agent/agent.py \
  --target https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --scenario all \
  --keycloak-url https://keycloak-keycloak.apps.example.alolivei.tamlab.rdu2.redhat.com \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret \
  --no-verify
```

### Token Test (Manual)

```bash
# Get a token
TOKEN=$(curl -sk -X POST \
  https://keycloak-keycloak.apps.example.alolivei.tamlab.rdu2.redhat.com/realms/agents/protocol/openid-connect/token \
  -d "grant_type=client_credentials&client_id=deployment-agent&client_secret=deployment-agent-secret" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# Use it
curl -sk -H "Authorization: Bearer $TOKEN" \
  https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com/api/deployments

# Try secrets (should get 403)
curl -sk -H "Authorization: Bearer $TOKEN" \
  https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com/api/secrets
```

### Product Stack

| Product | Version | Namespace |
|---|---|---|
| Red Hat build of Keycloak (RHBK) | 26.6 | keycloak |
| OpenShift Container Platform | 4.22 | - |
| llama.cpp + IBM Granite 4.2 3B | server-b9994 / Q4_K_M | llm-serving |
| Red Hat Kubernetes MCP Server | v0.0.65 | mcp-server |
| Red Hat build of OpenTelemetry | 3.10 | agent-demo |
| Red Hat build of Perses (COO) | 1.5 | agent-demo |
