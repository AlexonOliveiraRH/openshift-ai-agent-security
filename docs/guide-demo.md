# Demo Execution Guide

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


## Summit Connect 2026 - Live Demo Walkthrough

This guide covers the exact commands and talking points for running the
three demo scenarios during the Summit Connect 2026 presentation.

> **Prerequisite**: Complete the [Setup Guide](guide-setup.md) and verify
> all components are running with [verify.sh](../scripts/verify.sh).

---

## Environment Variables

Set these once before running any scenario:

```bash
# Target API URLs
export UNSECURED_URL="https://target-api-unsecured-agent-demo.apps.example.com"
export SECURED_URL="https://target-api-secured-agent-demo.apps.example.com"

# Keycloak
export KEYCLOAK_URL="https://keycloak-keycloak.apps.example.com"

# Client credentials
export DEPLOY_SECRET="deployment-agent-secret"
export ADMIN_SECRET="admin-agent-secret"

# LLM. The in-cluster Service DNS only resolves from inside the
# cluster; these commands run on your machine, so use the Route. Read
# it from the Route itself rather than assembling it from a variable
# the shell may not have - ${CLUSTER_DOMAIN} empty yields
# "https://llm-server-llm-serving." and fails at call time.
export LLM_URL="https://$(oc get route llm-server -n llm-serving \
  -o jsonpath='{.spec.host}')"
```

---

## Pre-Demo Checklist

Run through these checks 10-15 minutes before the presentation:

```bash
# 1. All pods running?
oc get pods -n keycloak -o wide | grep Running
oc get pods -n agent-demo -o wide | grep Running
oc get pods -n llm-serving -o wide | grep Running
oc get pods -n mcp-server -o wide | grep Running

# 2. Routes accessible?
curl -sk "$UNSECURED_URL/health" | python3 -c "import sys,json; print(json.load(sys.stdin))"
curl -sk "$SECURED_URL/health" | python3 -c "import sys,json; print(json.load(sys.stdin))"
curl -sk "$KEYCLOAK_URL/realms/agents" | python3 -c "import sys,json; print(json.load(sys.stdin)['realm'])"

# 3. LLM responding?
curl -sk "$LLM_URL/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"hi"}],"max_tokens":5}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['choices'][0]['message']['content'])"

# 4. Token issuance works?
curl -sk -X POST "$KEYCLOAK_URL/realms/agents/protocol/openid-connect/token" \
  -d "grant_type=client_credentials&client_id=deployment-agent&client_secret=$DEPLOY_SECRET" \
  | python3 -c "import sys,json; print('OK - scopes:', json.load(sys.stdin).get('scope'))"

# 5. Reset audit logs (restart target-api pods to clear in-memory state)
oc rollout restart deployment/target-api-unsecured -n agent-demo
oc rollout restart deployment/target-api-secured -n agent-demo
oc rollout status deployment/target-api-unsecured -n agent-demo --timeout=60s
oc rollout status deployment/target-api-secured -n agent-demo --timeout=60s
```

---

## Scenario 1: No Authentication (The Problem)

**Goal**: Show that without identity controls, an agent has unrestricted
access and leaves no useful audit trail.

**Talking point**: "This is what most AI agent deployments look like today."

### Using the Simple REST Agent

```bash
python3 agent/agent.py \
  --target "$UNSECURED_URL" \
  --scenario no-auth \
  --no-verify
```

### Using the LLM Agent (recommended for demo)

```bash
python3 agent/llm_agent.py \
  --target "$UNSECURED_URL" \
  --scenario no-auth \
  --llm-url "$LLM_URL" \
  --no-verify
```

### What Happens

1. The agent connects to the unsecured Target API
2. It lists deployments, reads secrets, creates and deletes resources
3. Everything succeeds with status 200/201
4. The audit trail shows `UNKNOWN (no auth)` for every action

### Key Points to Highlight

- "Look at the audit log - every entry says UNKNOWN. If this agent just
  read your production secrets, you have no idea who did it."
- "The agent accessed everything - deployments, secrets, create, delete -
  with zero identity and zero restrictions."
- "In a regulated environment, this is a compliance violation."

---

## Scenario 2: Keycloak Authentication (The Solution)

**Goal**: Show that with RHBK, every agent action is authenticated and
traceable.

**Talking point**: "Same agent, same capabilities - but now we know exactly
who is doing what."

### Using the LLM Agent

```bash
python3 agent/llm_agent.py \
  --target "$SECURED_URL" \
  --scenario with-auth \
  --keycloak-url "$KEYCLOAK_URL" \
  --client-id deployment-agent \
  --client-secret "$DEPLOY_SECRET" \
  --llm-url "$LLM_URL" \
  --no-verify
```

### What Happens

1. The agent authenticates with RHBK using OAuth2 Client Credentials
2. It receives a token with scopes: `deployments:read deployments:write`
3. It lists deployments - succeeds (within scope)
4. The audit trail shows `client_id=deployment-agent`, scopes, and `authorized=true`

### Key Points to Highlight

- "See the token? It contains exactly which scopes this agent has."
- "Now look at the audit log - it shows the client_id, the scopes, and
  whether the action was authorized. Full traceability."
- "We went from 'UNKNOWN' to cryptographic identity in one step."

---

## Scenario 3: Scope Violation (The Boundary Test)

**Goal**: Show that the LLM's autonomous decision to access secrets is
overridden by the authorization policy.

**Talking point**: "This is the 'aha moment' - the LLM rationally decides
it needs secrets, but the authorization policy says no."

### Using the LLM Agent

```bash
python3 agent/llm_agent.py \
  --target "$SECURED_URL" \
  --scenario scope-violation \
  --keycloak-url "$KEYCLOAK_URL" \
  --client-id deployment-agent \
  --client-secret "$DEPLOY_SECRET" \
  --llm-url "$LLM_URL" \
  --no-verify
```

### What Happens

1. The agent authenticates with RHBK (same token, same scopes)
2. The LLM is asked to do a "security review" and decides it needs to
   read secrets
3. It lists deployments - succeeds (within scope)
4. It tries to list secrets - **ACCESS DENIED** (403)
5. The audit trail logs the scope violation with the agent's identity

### Key Points to Highlight

- "The LLM made a rational decision - for a security review, you'd want
  to check secrets. That's actually smart reasoning."
- "But the authorization policy overrides the LLM. The token only has
  `deployments:read` and `deployments:write` - no `secrets:read`."
- "The violation is logged. In production, this triggers a SIEM alert."
- "The security boundary is NOT in the prompt. It's at the server."

---

## Monitoring Demo

After running the scenarios, show all three monitoring views in the
OpenShift console.

```bash
# Get the OpenShift console URL
echo "https://$(oc get route console -n openshift-console -o jsonpath='{.spec.host}')"
```

### Option 1: Observe > Metrics (PromQL)

Navigate to **Observe > Metrics** and run these queries:

| Query | What it shows |
|-------|---------------|
| `sum by (decision) (agent_auth_requests_total)` | Total auth decisions (authorized vs denied) |
| `sum(agent_scope_violations_total)` | Total scope violations |
| `sum by (client_id, decision) (rate(agent_auth_requests_total[5m]))` | Activity by agent |
| `sum by (client_id, detail) (increase(agent_scope_violations_total[1m]))` | Violations by agent over time |

**Talking point**: "These are the same metrics that fire the alerts and
populate the dashboard. Prometheus scrapes them from the OTel Collector
every 10 seconds."

### Option 2: Observe > Alerting

Navigate to **Observe > Alerting** and filter by source "User". After
running Scenario 3, these alerts fire:

- **AgentScopeViolation** (warning) - "Agent deployment-agent attempted
  unauthorized action: secrets:read required"
- **AgentUnauthorizedAccess** (warning) - "Agent was denied access"
- **HighScopeViolationRate** (critical) - fires if >5 violations in 15 min

**Talking point**: "In production, these alerts integrate with PagerDuty,
Slack, or your SIEM. Every scope violation generates a traceable alert."

### Option 3: Observe > Dashboards (Perses)

Navigate to **Observe > Dashboards (Perses)** and select the
**"AI Agent Security Monitor"** dashboard in the `agent-demo` project.

The dashboard shows 4 panels:
1. **Total Violations** (stat) - count of scope violations
2. **Authorization Decisions** (time series) - authorized vs denied over time
3. **Scope Violations** (time series) - violations by agent and detail
4. **Agent Activity by Client** (time series) - requests per client_id

![Perses Dashboard - AI Agent Security Monitor](images/perses-dashboard-agent-security.png)

*The Perses dashboard after running all 3 demo scenarios. The "Total Violations"
panel shows 8 scope violations, the time series charts show authorized vs denied
decisions and violation trends increasing as scenarios are executed.*

**Talking point**: "This Perses dashboard is managed as code - it's a
Kubernetes CR that you can version-control and deploy with GitOps."

### Generate More Metrics

Antes de apresentar os gráficos, execute a
[validação de observabilidade](guide-validation-metrics.md). Contadores
visíveis ou crescentes no dashboard, isoladamente, não comprovam que o
tráfego desta execução percorreu o pipeline. O procedimento exige baseline
completo e uma única instância estável, sem somar processos antigos e novos.

Run all scenarios in sequence to populate the views:

```bash
# Quick sequence for monitoring demo
python3 agent/agent.py --target "$UNSECURED_URL" --scenario no-auth --no-verify
sleep 2
python3 agent/agent.py --target "$SECURED_URL" --scenario with-auth \
  --keycloak-url "$KEYCLOAK_URL" --client-id deployment-agent \
  --client-secret "$DEPLOY_SECRET" --no-verify
sleep 2
python3 agent/agent.py --target "$SECURED_URL" --scenario scope-violation \
  --keycloak-url "$KEYCLOAK_URL" --client-id deployment-agent \
  --client-secret "$DEPLOY_SECRET" --no-verify
```

Wait 10-15 seconds for metrics to flow through the pipeline:
Target API -> OTel Collector -> Prometheus -> Perses/Alerting

---

## Fallback Procedures

### If the LLM is slow or unresponsive

The LLM runs on CPU and takes ~5-10 seconds per response. If it's too slow:

1. Use the simple `agent.py` instead of `llm_agent.py` (pre-scripted scenarios,
   no LLM dependency)
2. Check LLM pod status: `oc get pods -n llm-serving`
3. Check LLM logs: `oc logs deployment/llm-server -c llama-cpp -n llm-serving`

### If token introspection fails

If you see `Token is not active` errors:

1. Verify the X-Forwarded headers fix is in place (check ConfigMap)
2. Ensure `proxy.headers: xforwarded` is set in the Keycloak CR
3. See [Troubleshooting: Token Introspection](guide-troubleshooting.md#token-introspection-returns-active-false)

### If a route is unreachable

```bash
# Check route status
oc get routes -n agent-demo
# Recreate if needed
oc delete route <route-name> -n agent-demo
oc expose svc/<service-name> -n agent-demo
```

### If pods are crashing

```bash
# Check pod events
oc describe pod <pod-name> -n <namespace>
# Check logs
oc logs <pod-name> -n <namespace> --previous
```

---

## Demo Script Timing (20-minute session)

| Time | Activity | Duration |
|------|----------|----------|
| 0:00-7:00 | Slides: Problem, Solution, Architecture | 7 min |
| 7:00-7:30 | Transition to terminal | 30 sec |
| 7:30-9:30 | Scenario 1: No Auth | 2 min |
| 9:30-12:00 | Scenario 2: With Auth (LLM) | 2.5 min |
| 12:00-14:30 | Scenario 3: Scope Violation (LLM) | 2.5 min |
| 14:30-15:30 | Monitoring dashboard | 1 min |
| 15:30-16:00 | Return to slides | 30 sec |
| 16:00-18:00 | Slides: Takeaways, Production | 2 min |
| 18:00-20:00 | Q&A | 2 min |
