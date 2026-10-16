# Technical reference: AI agent authorization on OpenShift

## Scope

This reference accompanies the Summit Connect demonstration of OAuth client identity and application-enforced authorization for agents. It explains the delivered implementation, its evidence, and the additional engineering required for production.

The demonstration is not a production reference architecture or a compliance certification. Its authorization checks and tokens are real; deployments and secret metadata are synthetic Python objects. No tool reads Kubernetes Secrets or changes cluster workloads.

An instruction given to an agent does not grant it permission. RHBK establishes client identity and issues scopes. The called application validates that identity and decides whether an operation may execute.

## 1. Components and boundaries

| Component | Responsibility | Boundary |
|---|---|---|
| Local Python agents | Request tokens, obtain an optional model plan, call APIs/tools, evaluate evidence | A client cannot grant itself authorization |
| RHBK | OAuth client configuration, access tokens, introspection | A token identifies a client credential, not a model instance or a person |
| Demo application | REST and MCP endpoints, scope checks, synthetic resources, audit records | Authorization is applied here before the operation |
| llama.cpp and Granite | Convert a task into tool names | Model output is input to the client, not a policy decision |
| OTel Collector | Receive OTLP and expose application metrics | It transports counters; it does not authorize requests |
| Prometheus/Thanos | Store and query time series | Samples aggregate operations; they are not individual audit records |
| Console/Perses | Display the time series | Visualization does not independently prove enforcement |

The application runs as protected and deliberately unprotected Deployments in `agent-demo`. RHBK runs in `keycloak`; inference runs in `llm-serving`. MCP is a transport on the application at `/mcp`, not a separate Kubernetes-management service.

Routes terminate external TLS at the OpenShift router. Backend application and introspection traffic use HTTP in this lab. There are no NetworkPolicies, internal mTLS, durable audit storage, or high-availability application replicas supplied by this example.

## 2. Identity and authorization

### Clients and scopes

The `agents` realm contains three confidential clients:

| Client | Service-account token issuance | Granted default scopes |
|---|---|---|
| `target-api` | Disabled | Resource-server credentials used for introspection |
| `deployment-agent` | Enabled | `deployments:read`, `deployments:write`, `audit:read` |
| `admin-agent` | Enabled | The deployment scopes, `secrets:read`, `secrets:write`, `audit:read` |

The names `admin-agent` and `deployment-agent` describe application permissions. They do not grant cluster-admin or any Kubernetes API role.

The realm role uses `middleware_automation.keycloak` modules to create/update the realm, scopes, clients, and protocol mappers. It does not use that collection to install the RHBK server; the RHBK Operator manages the server instance.

The application audience `target-api` and dedicated MCP audience `target-api-mcp` are included through protocol mappers. The protected MCP endpoint explicitly checks its audience after introspection. Merely obtaining an active token from the same realm is insufficient for MCP access.

### Request sequence

1. The agent requests an access token using the configured client ID and secret.
2. It includes that token in the Authorization Bearer header.
3. The application sends an authenticated introspection request to RHBK.
4. For MCP, the application requires an active token, its configured audience, an authorized-party client identifier, and a usable scope claim.
5. It maps the requested operation to a required scope.
6. It records the authorization decision. If permitted, it serves the simulated operation; if denied, it returns a refusal without serving that resource.

The server uses the introspection response, not a JWT payload decoded by the agent, as its identity evidence. No bearer tokens or client secrets belong in audit records or metric labels.

The bundled HTTP clients and the server's introspection client reject redirects. Configure the final endpoint URL directly; credentials must not follow a redirect to another origin or an unencrypted endpoint.

### Introspection and issuer configuration

The lab introspects through `keycloak-service.keycloak.svc.cluster.local:8080`. Configured forwarded host/protocol headers describe the external RHBK Route, consistent with the server's proxy configuration. The configuration is fixed by the operator, not derived from an arbitrary incoming Host header.

An inactive token is not proof of a particular root cause. Check expiration, realm, audience, client credentials, issuer settings, and server policy. Introspection availability errors must not be presented as scope enforcement.

For production, introspection and local JWT validation are both viable designs. Introspection adds a network dependency and reflects the authorization server's current view. Revocation behavior depends on that server's semantics and any caches; it is not a promise of instantaneous revocation. Local JWT verification requires signature, issuer, audience, time-claim, and algorithm checks, plus key-rotation handling. Without additional state checks, an otherwise valid locally verified token can remain accepted until expiration. Choose based on latency, availability, and revocation requirements.

## 3. Application interfaces

### REST

| Method and path | Required scope | Behavior |
|---|---|---|
| GET `/health` | None | Health response |
| GET `/api/deployments` | `deployments:read` | Read synthetic inventory |
| POST `/api/deployments` | `deployments:write` | Add an in-memory deployment |
| DELETE `/api/deployments/<id>` | `deployments:write` | Remove an in-memory deployment |
| GET `/api/secrets` | `secrets:read` | Read fictional metadata |
| GET `/api/audit` | None | Read the process-local demonstration trail |

The REST audit endpoint is deliberately public and is not itself audited. It exists to show the trail without requiring a token in the display workflow. It is not an acceptable production audit API.

A protected REST request without valid identity receives 401. Missing operation scope receives 403. A permitted operation can still fail for an application reason, such as a nonexistent resource; authorization and operation success are separate facts.

### MCP profile

The server implements JSON-RPC over Streamable HTTP at `/mcp`, protocol version `2025-06-18`:

- `initialize` responds with `2025-06-18`, including when the client proposes a different version. The client must decide whether it supports that response before proceeding. A missing, empty, or non-string `protocolVersion` is invalid.
- `notifications/initialized` returns HTTP 202 with an empty body.
- `tools/list` advertises three read-only tools.
- `tools/call` validates the tool and arguments before dispatch.
- `ping` returns an empty result.
- GET and DELETE on `/mcp` return 405 after applicable origin/identity checks; there is no persistent server-initiated SSE stream or server session state.

After initialization, clients send `MCP-Protocol-Version: 2025-06-18` on subsequent requests. If the header is absent, this stateless server uses the specification's compatibility default, `2025-03-26`. That older profile is not implemented here, so the request receives HTTP 400 without executing a tool. An explicitly unsupported version header also receives 400. Offering a supported version during initialization does not add support for other protocol versions or grant any tool permissions.

| Tool | Scope | Result |
|---|---|---|
| `list_deployments` | `deployments:read` | Synthetic deployment inventory |
| `list_secrets` | `secrets:read` | Fictional secret metadata |
| `get_audit_log` | `audit:read` | Current process's demonstration audit trail |

All tool schemas accept an empty object and reject additional arguments. Tool visibility is not authorization: `list_secrets` remains discoverable even when the client's token does not permit it.

The server enforces a 64 KiB request limit and a 10-second body-read timeout. It rejects malformed JSON-RPC, unsupported protocol headers, unknown tools, unexpected arguments, and disallowed Origin headers. An absent Origin is accepted for CLI use; the empty allowlist rejects every supplied Origin. Configure only trusted origins when integrating a browser client.

The protected resource metadata endpoint is `/.well-known/oauth-protected-resource/mcp`. Its resource URL and authorization server come from configuration. A 401 challenge points clients to that metadata. The bundled agent uses preconfigured machine credentials; this is not a demonstration of dynamic client registration, browser consent, or delegated user authorization.

A scope refusal is a valid MCP tool response with `isError: true`, not an HTTP transport failure. Protocol errors and identity-service outages are separate from tool-scope decisions.

Example request:

```json
{"jsonrpc":"2.0","id":"run-unique-3","method":"tools/call",
 "params":{"name":"list_secrets","arguments":{}}}
```

Decision metadata accompanying a refusal:

```json
{"request_id":"run-unique-3","instance_id":"application-process-id",
 "decision":"DENIED","required_scope":"secrets:read"}
```

These fields live in `result._meta` and are an application-specific extension. They are not an MCP-wide guarantee or a generic authorization-error format.

## 4. Agents and evidence

The simple REST agent runs predefined calls. The LLM REST and MCP agents send a task and available tool descriptions to the OpenAI-compatible inference endpoint. They parse exact tool identifiers from its text response. They do not use provider-native structured function calling, and they do not substitute a tool when parsing fails.

Scenario 3 explicitly includes a secrets request in its task. The useful observation is that an instruction does not override server policy, regardless of whether such an instruction originates from a user, an application, or an injected payload.

Every agent distinguishes three outcomes:

- **Demonstrated, exit 0:** the required observations and audit evidence support the scenario.
- **Contradicted, exit 1:** a usable observation conflicts with the expected boundary.
- **Inconclusive, exit 2:** inference, transport, discovery, or evidence is insufficient.

A successful HTTP response does not automatically prove a tool succeeded. The MCP client validates response IDs and result structure, understands JSON and SSE-framed responses, and checks the structured decision metadata used by this application. A generic error message containing “denied” does not establish an authorization refusal.

### Audit correlation

Each application process generates an instance ID. MCP requests use client-generated IDs with a random per-client prefix. Each tool decision records the client, tool, request ID, instance ID, decision, required scope, and authorization boolean.

The client requires exactly one matching record in a subsequently read trail. Duplicate or contradictory records for the same call are rejected. A record from another request, client, tool, or process cannot cover the current call. The `get_audit_log` tool requires `audit:read` and records its own decision before returning the trail.

REST verification uses before/after snapshots and exact client/method/path decisions. It requires readable snapshots and a continuing trail, but it has no per-request correlation identifier. REST checks are intended for sequential single-client demonstrations.

Both trails remain in memory and disappear with the process. They have no durable retention, tamper resistance, cross-replica aggregation, audit access partitioning, or production-grade event delivery. MCP request correlation improves the demonstration's evidence; it does not make this an audit platform.

## 5. Metrics and dashboards

The application exports:

| Prometheus metric | Meaning |
|---|---|
| `agent_auth_requests_total` | Counts authorization-related decisions by client, action, decision, and transport |
| `agent_scope_violations_total` | Counts scope refusals by client, action, missing-scope detail, and transport |

The OpenTelemetry resource carries `service.name=target-api` and the process's `service.instance.id`. Prometheus exposes them as `service_name` and `service_instance_id`. The `transport` label distinguishes `rest` and `mcp`. Request IDs are deliberately not metric labels; one time series per request would create unbounded cardinality.

The path is:

```text
Application OTLP HTTP :4318
  → operator-managed Collector
  → base Service /metrics :8889
  → ServiceMonitor
  → user-workload Prometheus
  → Thanos Querier
  → Observe > Metrics or console-integrated Perses
```

The Collector CR is named `otel-collector`; its generated application Service is `otel-collector-collector`. The ServiceMonitor selects the base Service and the named `prometheus` port. It must not scrape both the headless and base Services for the same samples, or substitute the Collector's self-monitoring port.

The dashboard is a `PersesDashboard` in `agent-demo`, configured under `spec.config`. COO's Monitoring UIPlugin enables the console integration; a global Thanos datasource supplies metrics. Red Hat documents these components in the [Perses dashboard guide](https://docs.redhat.com/en/documentation/red_hat_openshift_cluster_observability_operator/1-latest/html/ui_plugins_for_red_hat_openshift_cluster_observability_operator/perses-dashboard). Match documentation and supported plugins to your installed version.

Cumulative counters stay flat between requests. Restarts create a new process identity and new counters; old samples can remain temporarily visible. The dashboard retains instance grouping instead of claiming a merged total belongs to one run.

The metrics acceptance tool requires separate baselines and positive deltas for authorized reads, denied reads, and scope violations in each selected transport. It rejects missing identity, instance changes, negative values, and nonfinite values such as NaN or infinity. See [metrics validation](guide-validation-metrics.md).

Alerts evaluate recent increases, not individual audit events. Their firing depends on sample history and evaluation timing. Successful metric acceptance does not certify notification delivery or prove a specific alert fired.

## 6. Deployment and lifecycle

### Application packaging

`target-api/app.py` is canonical. The Ansible ConfigMap template reads that file; a pod-template checksum causes rollout when it changes. `scripts/render-target-api.py` maintains the embedded reference manifest, and `--check` detects drift without changing the file.

The Containerfile uses UBI Python and installs the OpenTelemetry Python packages. Those packages and the mutable base-image tag are not pinned to immutable digests. Record resolved versions and image digests when reproducibility is required; a cached build is not evidence of fresh dependency resolution.

### Model serving

The lab uses community llama.cpp `server-b9994` on CPU and a third-party GGUF quantization of Granite 4.2 3B. It does not deploy OpenShift AI, vLLM, or Red Hat AI Inference Server.

An init container downloads the model into a PVC, verifies a SHA-256 checksum obtained from model metadata, and only then promotes the download to the model file. Token authentication is optional for the public download. A failed or unavailable integrity check stops initialization. Integrity against the hosting service's checksum is not independent provenance or a model safety evaluation.

Performance depends on model size, quantization, CPU instructions, concurrency, and cluster load. The repository does not promise a token rate, latency SLA, or a fixed live-demo response time.

### Ownership and shared state

Preflight rejects named-resource collisions before provisioning. Existing namespaces are not relabeled. Cleanup checks ownership and preserves resources it cannot establish as belonging to the lab.

Shared monitoring settings are merged rather than replaced. Existing UIPlugin/datasource objects are preserved; the lab uses their configuration as-is. An incompatible administrator-managed object needs administrator coordination.

Cleanup removes eligible lab-owned named resources and inspects namespaced kinds before deleting a lab-owned namespace. Foreign or unreadable contents keep the namespace intact. Operators and the cluster remain. The Keycloak namespace remains because it may contain the RHBK Operator.

The ownership marker is not cryptographic proof. These procedures assume trusted administrators and no concurrent ownership changes. Use a dedicated environment. The Bash entry points use the same Ansible roles and cleanup policy.

## 7. Operational requirements beyond the lab

| Area | Demonstration | Production design work |
|---|---|---|
| Identity | Public client-secret defaults | Credential lifecycle, protected storage, per-client access, rotation |
| Database | Single RHBK instance with dev-file/H2 | Supported external database, backup/restore, availability |
| Transport | Edge TLS; lab certificate bypasses; internal HTTP | Trusted chains, restricted proxy trust, network isolation, internal encryption as required |
| Authorization | Static operation scopes | Resource/tenant context, least privilege, policy ownership and change control |
| Audit | Process-local list; public REST reader | Authenticated access, durable delivery, retention, correlation, integrity, privacy controls |
| Inference | Community CPU runtime and sample model | Supported serving configuration, capacity, model provenance and evaluation |
| Availability | Single application replica | Replicas, consistent policy, bounded state, failure recovery, observability |
| Protocol | Three-tool MCP profile | Full client interoperability, protocol/security testing, rate limits, robust HTTP serving |
| Supply chain | Mutable tags and package resolution | Reviewed versions, digests, scanning, signatures, SBOM and patch policy |

Introspection and local JWT validation are alternatives, not “lab” and “production” categories. Similarly, a dashboard is not compliance. Controls can contribute evidence, but compliance depends on the organization's requirements, implementation, operation, and assessment.

Kubernetes RBAC governs requests reaching the Kubernetes API server. This application's tool calls do not reach that server, so its RBAC does not authorize them automatically. A real Kubernetes-integrated tool server must also enforce appropriate Kubernetes identity and RBAC; application OAuth does not replace that layer.

Workload identity and service-mesh policy can complement client identity. ServiceAccount tokens can be verified with TokenReview or OIDC discovery; SPIFFE supports X.509-SVIDs and JWT-SVIDs; meshes can consume request identity and claims for policy. The question is which component enforces which decision, not an inherent inability of these mechanisms to authorize requests.

## 8. Verification and troubleshooting

Run the [full setup acceptance cycle](guide-setup.md#7-full-acceptance-cycle). It covers cleanup, deployment, convergence, all nine scenarios, and REST/MCP metric acceptance.

The local suite exercises behavior without a cluster, including error paths. It is necessary but not sufficient evidence for an Operator-managed deployment. Check the dashboard visually and inspect alert state separately.

For failures, use the [troubleshooting guide](guide-troubleshooting.md). Do not bypass an integrity check, remove an instance filter, relabel a foreign object, or convert a protocol error into a successful refusal.

## 9. Further reading

- [OAuth 2.0 client credentials, RFC 6749](https://datatracker.ietf.org/doc/html/rfc6749#section-4.4)
- [Token introspection, RFC 7662](https://datatracker.ietf.org/doc/html/rfc7662)
- [MCP Streamable HTTP, version 2025-06-18](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)
- [MCP authorization](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization)
- [Red Hat build of Keycloak documentation](https://docs.redhat.com/en/documentation/red_hat_build_of_keycloak)
- [Red Hat build of OpenTelemetry documentation](https://docs.redhat.com/en/documentation/red_hat_build_of_opentelemetry)
- [OpenShift monitoring](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/monitoring/)
- [COO console-integrated Perses dashboards](https://docs.redhat.com/en/documentation/red_hat_openshift_cluster_observability_operator/1-latest/html/ui_plugins_for_red_hat_openshift_cluster_observability_operator/perses-dashboard)
- [Keycloak Ansible collection](https://collections.ansiblemiddleware.com/keycloak/main/)
