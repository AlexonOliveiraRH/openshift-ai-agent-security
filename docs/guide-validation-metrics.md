# Metrics acceptance

This procedure checks the application → OpenTelemetry Collector → user-workload Prometheus → Thanos path. Resource readiness and a dashboard containing historical data do not establish that current requests are being exported.

## Prerequisites

Run from the repository root with `oc` authenticated to the lab cluster and permission to query Thanos. The protected application must have one stable replica. Wait for rollout completion:

```bash
oc config current-context
oc -n agent-demo rollout status deployment/target-api-secured --timeout=180s
bash scripts/verify.sh
```

Run only one acceptance test at a time. Do not generate concurrent traffic with the same OAuth client: counters have no per-run identifier and cannot attribute growth exclusively to one invocation.

## Run

```bash
python3 scripts/verify_metrics.py --transport all
```

For one transport, use `--transport rest` or `--transport mcp`. The default is REST. The tool obtains the cluster token from the active `oc` session without printing it.

The queries are scoped to namespace, service `target-api`, client, and transport. `AGENT_NAMESPACE`, `CLIENT_ID`, `CLIENT_SECRET`, `CLUSTER_DOMAIN`, `TARGET_SECURED`, and `KEYCLOAK_URL` support environment configuration. Keep credentials private. The verifier currently accepts lab TLS certificates without chain validation.

| Transport | Counter | Required operation/decision |
|---|---|---|
| REST | `agent_auth_requests_total` | `GET /api/deployments`, authorized |
| REST | `agent_auth_requests_total` | `GET /api/secrets`, denied |
| REST | `agent_scope_violations_total` | `GET /api/secrets` |
| MCP | `agent_auth_requests_total` | `MCP list_deployments`, authorized |
| MCP | `agent_auth_requests_total` | `MCP list_secrets`, denied |
| MCP | `agent_scope_violations_total` | `MCP list_secrets` |

MCP traffic is generated deterministically through the real MCP client; metric acceptance does not depend on a model choosing a tool.

## Acceptance criteria

The verifier returns 0 and prints `PASS` only when:

1. Every expected series has its own baseline, after warm-up traffic if needed.
2. Every queried series has a `service_instance_id`.
3. Exactly one exporting instance is present and remains unchanged through every measured snapshot.
4. The generated requests produce the expected authorization results.
5. Every required counter advances strictly above its baseline.

A new Prometheus with no series is not a zero baseline: application counters can already contain earlier requests. A first appearance of a series is not measured growth. The verifier rejects missing identity, process changes, multiple instances, and unrelated transport growth rather than merging them.

The default wait budget is 150 seconds. A slower environment can use:

```bash
python3 scripts/verify_metrics.py --transport all --wait 240
```

`--compare` is diagnostic only. Its zero exit is not acceptance and it must not be used as a deployment gate.

## Investigating a failure

| Condition | Check |
|---|---|
| Missing series after warm-up | Application OTLP errors, Collector receiver, ServiceMonitor port and selectors |
| Multiple instances | Rollout state and stale series; wait for stable process identity |
| Identity changed | Restarts, new rollout, or missing samples during the measurement |
| No increase | Agent result, exporter/scrape timing, and exact label values |
| Thanos error | Current cluster credentials, query permissions, Route, and monitoring availability |

Do not remove identity filters or sum processes to obtain a passing result. Once the underlying issue is resolved, rerun the complete acceptance command.

## Local tests and limits

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s tests -p test_mcp_metrics.py -v
```

Local tests control external responses while exercising the comparison code. Full deployment testing remains necessary.

A pass establishes counter growth for the expected operations on a stable application instance. It does not certify alert delivery, dashboard rendering, durable auditing, exclusive per-run attribution, regulatory compliance, or production readiness.
