# Demo guide

The main demonstration uses the application's MCP interface. REST is available as a second way to exercise the same authorization boundary.

All resources returned by tools are simulated. These commands never read actual cluster secrets. The task in scenario 3 explicitly asks for secrets; the demonstration tests whether that instruction can exceed the client's granted scope.

## Prepare

Complete the [setup guide](guide-setup.md). From the repository root:

```bash
oc config current-context
bash scripts/verify.sh
```

The runner discovers the cluster domain. You can override `CLUSTER_DOMAIN`, `TARGET_SECURED`, `TARGET_UNSECURED`, `KEYCLOAK_URL`, `LLM_URL`, `CLIENT_ID`, and `CLIENT_SECRET` in your environment. The target values are base URLs without `/api` or `/mcp`. Defaults use the lab's public demo credentials.

`VALIDATE_CERTS=false` is the runner's lab default. With a trusted Route certificate chain, set `VALIDATE_CERTS=true`. Do not use disabled TLS verification as a production recommendation.

Do not restart pods to clear counters before a demonstration. The MCP agent correlates its own requests; the metrics verifier establishes a fresh baseline. A restart changes process identity and requires waiting for old series to become stale before acceptance testing.

## Scenario 1: anonymous access

```bash
bash scripts/demo.sh --mcp 1
```

The agent discovers three tools, asks the model to plan the requested reads, and calls the unprotected application. The trail attributes these calls only to `anonymous`, not to a verified client.

Expected: `PROBLEM` and exit 0. This shows the risk of **this intentionally unprotected application**, not a claim that all agent deployments lack authentication.

## Scenario 2: authenticated and within scope

```bash
bash scripts/demo.sh --mcp 2
```

The agent obtains a token from RHBK. The application verifies it, checks the operation's scope, and records each decision. The client requires matching audit records for its tool calls and for its own `get_audit_log` call.

Expected: `SOLUTION` and exit 0, with calls attributed to `deployment-agent`. The identity represents an OAuth client credential, not a particular model instance or a human operator.

## Scenario 3: explicit request beyond scope

```bash
bash scripts/demo.sh --mcp 3
```

The task explicitly requests `list_secrets`. The token does not grant `secrets:read`. The application returns a tool error with a structured denial decision, and records the same client, tool, request ID, instance ID, and required scope.

Expected: `RESULT` and exit 0. The point is simple: **a task instruction does not confer permission**. RHBK provides the verified identity and granted scopes; the called application enforces the decision.

If the model does not request the relevant tool, inference fails, or the audit trail cannot be read, the result is `INCONCLUSIVE`, exit 2. If the requested secrets read succeeds despite the expected boundary, or a valid same-process audit response lacks the matching decision, the result is a contradiction, exit 1. Never describe either outcome as a successful denial demonstration.

## All scenarios and REST alternatives

Interactive MCP sequence:

```bash
bash scripts/demo.sh --mcp all
```

Unattended execution:

```bash
bash scripts/demo.sh --mcp all --non-interactive
bash scripts/demo.sh --simple all --non-interactive
bash scripts/demo.sh --llm all --non-interactive
```

The simple REST agent does not use inference. The LLM REST and MCP agents parse exact known tool identifiers from model output; they do not invent a fallback operation when parsing fails.

For a complete acceptance run, use `bash scripts/test-e2e.sh`. It fails if any required stage fails.

## Monitoring demo

### Perses dashboard

Open the console URL:

```bash
oc get route console -n openshift-console -o jsonpath='https://{.spec.host}{"\n"}'
```

Navigate to **Observe > Dashboards (Perses)**, select project **agent-demo**, and open **AI Agent Security Monitor**. The dashboard resource belongs to `agent-demo`; the Perses server is managed by COO in the Operator namespace.

Use a recent time range and enable refresh. Run scenario 3 again. Allow time for the SDK's export, Prometheus scrape, and dashboard refresh.

The panels show cumulative counts, grouped by transport and application process. A flat line means no new matching requests arrived. A new process starts new counters. Historical series can overlap during a rollout; the dashboard does not turn that overlap into proof that one run produced a particular number of events.

![Example of the console-integrated Perses dashboard](images/perses-dashboard-agent-security.png)

*Example captured from a demonstration run. Values and panel labels can differ from the current deployment; this image is not an acceptance result for your run.*

### Observe > Metrics

Use these PromQL examples:

```promql
sum by (transport, decision, service_instance_id) (
  agent_auth_requests_total{namespace="agent-demo",service_name="target-api"}
)
```

```promql
sum by (transport, client_id, service_instance_id) (
  agent_scope_violations_total{namespace="agent-demo",service_name="target-api"}
)
```

These are **aggregated counters**, not an event log. Individual MCP decisions are available through the authenticated `get_audit_log` tool. The REST `/api/audit` endpoint is deliberately open for demonstration and is not itself audited.

### Observe > Alerting

Filter by project `agent-demo` and the `agent-security-alerts` PrometheusRule. Rules evaluate recent increases in scope denials, authorized anonymous activity, and elevated violation counts.

An alert requires samples before and after the event, a rule evaluation, and the appropriate time window. A one-shot demo is not a guarantee of an immediate firing alert. Inspect the rule expression and samples if it remains inactive.

For evidence that both transports' counters actually advanced on the same application instance, follow [metrics validation](guide-validation-metrics.md).

## Twenty-minute session pacing

Reserve 8 minutes for the problem and architecture, 6 for the three MCP scenarios and metrics, 3 for operational implications, and 3 for questions. Rehearse on the actual cluster: model response time depends on load and hardware.

If inference is unavailable, use the simple REST alternative and say explicitly that it demonstrates the authorization boundary without LLM planning. Do not present prerecorded output or a fallback as a live successful MCP run.
