# Demo Execution Guide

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
export UNSECURED_URL="https://target-api-unsecured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com"
export SECURED_URL="https://target-api-secured-agent-demo.apps.example.alolivei.tamlab.rdu2.redhat.com"

# Keycloak
export KEYCLOAK_URL="https://keycloak-keycloak.apps.example.alolivei.tamlab.rdu2.redhat.com"

# Client credentials
export DEPLOY_SECRET="deployment-agent-secret"
export ADMIN_SECRET="admin-agent-secret"

# LLM (internal service - use from within cluster or via route)
export LLM_URL="http://llm-server.llm-serving.svc.cluster.local:8080"
# Or via route:
# export LLM_URL="https://llm-server-llm-serving.apps.example.alolivei.tamlab.rdu2.redhat.com"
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

After running the scenarios, show the Perses dashboard to visualize the
authorization metrics.

### Open the Dashboard

```bash
# Get the OpenShift console URL
echo "https://$(oc get route console -n openshift-console -o jsonpath='{.spec.host}')"
```

Navigate to: **Observe > Dashboards > AI Agent Security - Authorization Dashboard**

Or access Perses directly if available via route.

### What to Show

1. **Authorization Decisions (Total)**: Bar chart showing authorized vs denied
2. **Scope Violations**: Counter showing how many violations were detected
3. **Requests by Agent**: Which agents made requests and their outcomes
4. **Timeline**: Authorization decisions over time (run scenarios again to
   see real-time updates)

### Generate More Metrics

Run all scenarios in sequence to populate the dashboard:

```bash
# Quick sequence for dashboard demo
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
Target API -> OTel Collector -> Prometheus -> Perses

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
