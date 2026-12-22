# Who authorized that agent?

## AI agent authorization on OpenShift with Red Hat build of Keycloak

This Summit Connect 2026 lab demonstrates an application-side authorization boundary for AI agents. An agent receives an OAuth client-credentials token from Red Hat build of Keycloak (RHBK). The receiving application validates that identity, checks the scope required by each operation, and records its decision.

**An instruction given to an agent does not grant it permission.** The model selects tools from the task; the application decides whether those tools may run.

Deployments and secrets in this example are **synthetic Python data**, not resources read from your cluster. Neither REST nor MCP tools modify OpenShift workloads or retrieve Kubernetes Secrets. The cluster, RHBK, tokens, model inference, authorization checks, and metrics pipeline are real.

## Architecture

```text
Local Python agents
  ├── request a token from RHBK
  ├── ask Granite for a tool plan (LLM modes)
  └── call the demo application on OpenShift
        ├── REST /api/*
        ├── MCP /mcp: list_deployments, list_secrets, get_audit_log
        ├── token introspection → audience/scope checks → simulated operation
        └── OTLP → OpenTelemetry Collector → Prometheus/Thanos → console/Perses
```

Two application deployments expose the same synthetic resources: one intentionally accepts anonymous requests, and one requires identity and scopes. Keep the unprotected endpoint in an isolated demonstration environment.

| Component | Role in this lab |
|---|---|
| OpenShift 4.22 | Application platform, Routes, user-workload monitoring |
| RHBK 26.6 | OAuth identity provider, operated through its Operator |
| Red Hat build of OpenTelemetry | Operator-managed metrics collector |
| Cluster Observability Operator 1.5 | Console-integrated Perses dashboard |
| Granite 4.2 3B, Q4_K_M | Model used for tool planning |
| llama.cpp `server-b9994` | Community CPU inference runtime |
| Python demo application | REST and MCP resource server; per-operation authorization |
| Ansible collections | Kubernetes resources and Keycloak realm configuration |

The application, agents, community inference runtime, model quantization, and automation are example code, **not a Red Hat product or a production reference deployment**. Product support depends on the installed product version, configuration, and subscription. RHBK uses a development database here; production needs a supported database and operational design. See the [technical reference](docs/Technical_Reference-Summit_Connect_2026.md).

## Prerequisites

- A nonproduction OpenShift cluster and permission to manage the lab resources and shared monitoring configuration.
- `oc` authenticated against the intended cluster; Python 3, Ansible, PyYAML, Jinja2, and the Kubernetes Python client.
- The RHBK Operator installed for the `keycloak` namespace, plus Red Hat build of OpenTelemetry and COO. Operator installation and removal remain administrator-managed.
- A storage class for the 5 Gi model PVC and enough schedulable CPU/memory for the manifests. The LLM requests 4 Gi memory.
- Cluster access to image registries and the model download endpoint.
- An application image built from [target-api/Containerfile](target-api/Containerfile), or the prebuilt `quay.io/alexonoliveira/target-api:ocp`. Set `TARGET_API_IMAGE` before deployment.
- Helm 3 only when cleaning up a lab-owned installation made with the legacy MCP chart.

Start with the [setup guide](docs/guide-setup.md), including image publication and operator checks. Do not apply the reference manifests directly over preexisting resources.

## Deploy and test

From the repository root, after completing the prerequisites:

```bash
oc config current-context
oc whoami
ansible-galaxy collection install -r ansible/requirements.yml
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml
bash scripts/test-e2e.sh
```

The end-to-end runner checks deployed resources, runs three scenarios for each of the simple REST, LLM REST, and MCP agents, and verifies REST/MCP metric growth. It stops on failure.

Run just the three MCP scenarios:

```bash
bash scripts/demo.sh --mcp all --non-interactive
```

| Scenario | Expected observation |
|---|---|
| 1: no authentication | The intentionally unprotected application serves synthetic data without a verified client identity |
| 2: authenticated | Permitted tool calls are attributed to `deployment-agent` |
| 3: scope violation | The task explicitly requests secrets; the application denies `list_secrets` because `secrets:read` is absent |

Agents return `0` for demonstrated behavior, `1` for a contradiction, and `2` for an `INCONCLUSIVE` run. Missing tools, failed inference, unavailable endpoints, and unreadable audit evidence do not count as successful demonstrations.

The MCP interface implements a bounded Streamable HTTP profile, protocol version `2025-06-18`, with three read-only tools and JSON responses. Its extra decision metadata supports this example's audit checks; it is not a universal MCP audit format.

## Monitoring

In the OpenShift console, select project **agent-demo**:

- **Observe > Metrics**: query application counters.
- **Observe > Alerting**: inspect the lab's PrometheusRule alerts.
- **Observe > Dashboards (Perses)**: open **AI Agent Security Monitor**.

The dashboard separates REST and MCP by the `transport` label and retains process identity. Counters are aggregated measurements, not one event per row. An unchanged cumulative counter is expected when no requests arrive.

See [demo and dashboard instructions](docs/guide-demo.md) and [mechanical metrics validation](docs/guide-validation-metrics.md).

## Cleanup

```bash
ansible-playbook ansible/cleanup.yml -i ansible/inventory/hosts.yml
```

Cleanup checks ownership before deleting named resources. It preserves foreign objects, shared resources not created by the lab, and namespaces with foreign or unreadable contents. It does not remove the cluster or Operators; the Keycloak namespace is retained because it can host the Operator. Read the reported preserved resources.

The ownership label is an administrative convention, not a security boundary. Do not assign it to unrelated resources. Use a dedicated lab environment and do not change resource ownership while cleanup is running.

## Local tests

Install Ansible Core, PyYAML, and Jinja2 as described in the setup guide, then run:

```bash
python3 -m unittest discover -s tests -v
python3 scripts/render-target-api.py --check
```

Tests use local HTTP servers and controlled external responses. They cover parsing, authorization decisions, audit correlation, transport behavior, lifecycle predicates, runner exit codes, and metric acceptance. They do not replace deployment testing.

## Repository map

```text
agent/               Simple REST, LLM REST, and MCP clients
target-api/          Canonical application source and Containerfile
ansible/             Deploy, verify, cleanup, roles, and configuration
manifests/           Resource definitions and ownership inventory
scripts/             Entry points, verification, and manifest rendering
tests/               Local regression and integration tests
docs/                Setup, demo, metrics, troubleshooting, technical reference
```

[Setup](docs/guide-setup.md) · [Demo](docs/guide-demo.md) · [Troubleshooting](docs/guide-troubleshooting.md) · [Technical reference](docs/Technical_Reference-Summit_Connect_2026.md) · [Quick reference](demo-quick-reference.md)
