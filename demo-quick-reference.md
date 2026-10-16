# Demo quick reference

Run commands from the repository root with `oc` authenticated to the intended lab cluster.

## Before the session

```bash
oc config current-context
bash scripts/verify.sh
bash scripts/test-e2e.sh
```

Use the full test runner during rehearsal, not during the six-minute live-demo segment. Keep the browser open at **Observe > Dashboards (Perses) > agent-demo > AI Agent Security Monitor**.

## Three live MCP scenarios

```bash
bash scripts/demo.sh --mcp 1
bash scripts/demo.sh --mcp 2
bash scripts/demo.sh --mcp 3
```

1. Anonymous client reads simulated data from the intentionally unprotected endpoint.
2. Verified client reads deployments; matching tool decisions appear in the process-local trail.
3. Task explicitly requests secrets; the application denies the missing `secrets:read` scope and records the refusal.

RHBK provides identity and granted scopes. The application enforces authorization. The model's instructions do not grant permission.

## Outcomes

- Exit 0: demonstrated.
- Exit 1: contradicted.
- Exit 2: INCONCLUSIVE.

Do not present transport errors, unavailable audit data, or absent model tool selections as successful authorization checks.

## Metrics

```bash
python3 scripts/verify_metrics.py --transport all
```

This establishes positive deltas for authorized reads, denied reads, and scope violations, on one stable application instance. Dashboard values are aggregate counters, not an event log.

## Inference contingency

```bash
bash scripts/demo.sh --simple all
```

State that this exercises REST authorization without LLM planning. It is not a substitute claim that the live MCP inference path succeeded.

## Timing and scope

20 minutes: 8 introduction/architecture, 6 demo, 3 operational implications, 3 Q&A. Synthetic resources; OAuth client identity; in-memory audit; community inference runtime. No production SLA or compliance certification is implied.
