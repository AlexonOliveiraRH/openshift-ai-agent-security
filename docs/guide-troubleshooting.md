# Troubleshooting

Use the exact failing stage and its output. Keep tokens, secrets, and kubeconfig files out of tickets, screenshots, and repository files. Do not overwrite or relabel a resource merely because preflight reports a collision.

## Deployment or cleanup refuses an existing resource

Inspect only the named resource and its ownership:

```bash
oc get deployment target-api-secured -n agent-demo -o jsonpath='{.metadata.labels}{"\n"}'
oc get namespace agent-demo -o jsonpath='{.metadata.labels}{"\n"}'
```

If it belongs to another workload, preserve it. Use an appropriate dedicated cluster or deliberately retarget the complete configuration. An ownership label is not permission to adopt an unrelated object.

If cleanup cannot enumerate namespace contents, fix API access or discovery and rerun cleanup. Unknown contents must not be treated as empty.

## Pod is Pending or not Ready

```bash
oc get pods -n agent-demo
oc get pods -n llm-serving
oc get events -n llm-serving --sort-by=.lastTimestamp
oc describe deployment llm-server -n llm-serving
oc get pvc llm-models -n llm-serving
```

Check requests, available scheduling capacity, taints, quotas, PVC binding, and image pull access. Do not force-delete a pod to detach storage. Resolve storage attachment through the supported storage workflow and allow the owning controller to converge.

## Model download or checksum fails

```bash
oc logs deployment/llm-server -n llm-serving -c download-model
```

A 401, 403, 404, or rate-limit response requires checking repository access, license terms, URL, and token permissions. If authentication is required, supply `HF_TOKEN` privately and reapply the `llm_server` role. The secret key expected by the manifest is `token`.

A missing or mismatched expected checksum must stop initialization. Do not skip validation to make the pod Ready. The download is verified before the temporary file becomes the model file. A checksum fetched from the same hosting service checks consistency, not independent publisher provenance.

## MCP initialization fails

```bash
python3 scripts/verify-mcp.py --no-verify
oc logs deployment/target-api-secured -n agent-demo --tail=80
```

- HTTP 401: missing/inactive token or wrong MCP audience. Check the realm, client credentials, and audience mapper.
- HTTP 503 from the application's authentication path: introspection is unavailable; this is not a scope denial.
- HTTP 403 before tool dispatch: inspect the Origin header and configured allowlist.
- HTTP 400/413: unsupported version header, malformed protocol input, or oversized request. During `initialize`, propose a nonempty string version and inspect the server's `result.protocolVersion`; it offers `2025-06-18` even if you requested another version. If your client supports it, send `notifications/initialized` and use `MCP-Protocol-Version: 2025-06-18` on subsequent requests. Without that header, the stateless server assumes `2025-03-26`, which this example does not implement, and returns 400.
- Missing expected tools: confirm the URL is the demo application's `/mcp`, not a Kubernetes management server.

Supported tools are `list_deployments`, `list_secrets`, and `get_audit_log`. `tools/list` exposes names; it does not grant execution permission.

## Token issuance works, but introspection fails

Check the configured external RHBK hostname and internal Service endpoint:

```bash
oc get keycloak keycloak -n keycloak -o yaml
oc get service keycloak-service -n keycloak
```

The lab uses an internal HTTP introspection request and configured forwarded host/protocol headers. These settings must agree with the external issuer. Do not infer every `active: false` response is an issuer mismatch: expiration, audience, realm, credentials, and server policy can also matter.

Reapply the documented identity/application configuration after correcting its source. In production, constrain trusted proxies and validate TLS; never trust arbitrary incoming forwarded headers.

## Agent reports INCONCLUSIVE or CONTRADICTED

`INCONCLUSIVE` means the evidence is insufficient: inference failed, no relevant tool was selected, transport failed, the audit trail could not be read, or the process changed. Inspect the preceding result rather than assuming authorization worked.

`CONTRADICTED` means the observations violate the scenario's expected contract, such as an out-of-scope read succeeding or a valid same-process trail lacking the current decision. Preserve the output, reproduce sequentially, and inspect token scopes and application behavior.

The prompt in scenario 3 requests secrets explicitly. Do not replace an absent model tool selection with a scripted success statement.

The agents request `chat_template_kwargs: {enable_thinking: false}` from the included llama.cpp runtime so the output budget is used for the short tool list. They consume only the final `message.content`, never `reasoning_content`, and require `finish_reason: stop` with nonempty text. A truncated or empty answer is an inference failure, not an authorization decision. If you change the runtime or model, verify its chat-template behavior and final-answer contract before running the demo. See the [llama.cpp chat-completions API](https://github.com/ggml-org/llama.cpp/blob/b9994/tools/server/README.md#post-v1chatcompletions-openai-compatible-chat-completions-api).

## Metrics absent or unexpectedly doubled

```bash
oc get svc -n agent-demo -l app.kubernetes.io/name=otel-collector-collector
oc get servicemonitor otel-collector-monitor -n agent-demo -o yaml
oc logs deployment/target-api-secured -n agent-demo --tail=80
oc logs deployment/otel-collector-collector -n agent-demo --tail=80
python3 scripts/verify_metrics.py --transport all
```

The application exports to port 4318. Prometheus scrapes the base Service's named `prometheus` port on 8889, not the Collector's internal telemetry port on 8888. Selecting both the base and headless Service can duplicate samples.

Check `transport`, `client_id`, action, namespace, and `service_instance_id` before comparing counts. Old process series can remain visible during staleness windows. Do not clear Prometheus or restart the application as a baseline procedure.

## Perses dashboard missing

```bash
oc get pods -A -l app.kubernetes.io/name=perses,app.kubernetes.io/managed-by=perses-operator
oc get uiplugin monitoring -o yaml
oc get persesglobaldatasource thanos-querier-global-datasource -o yaml
oc get persesdashboard agent-security -n agent-demo -o yaml
```

The Perses server runs in the namespace where COO was installed, which is not always `openshift-operators`. Use **Observe > Dashboards (Perses)** and project **agent-demo**. The UIPlugin must be type `Monitoring` with `monitoring.perses.enabled: true`. Dashboard fields belong under `spec.config`. Check availability conditions, user permissions, datasource resolution, and the COO documentation for your version.

The lab preserves existing shared objects. If an administrator-managed plugin or datasource is incompatible, coordinate its configuration with the owner. Do not install an upstream standalone Perses server as a substitute for the console integration.

## Dashboard line is flat or an alert is inactive

A cumulative counter stays flat without matching traffic. Run the relevant scenario and allow for export, scrape, and refresh delays. An `increase(...[5m])` alert additionally needs a suitable sample window and rule evaluation. See [metrics acceptance](guide-validation-metrics.md) for a mechanical check.
