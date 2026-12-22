# Setup guide

Run all commands from the repository root. Use a nonproduction cluster: this lab creates an intentionally unprotected endpoint and uses public demonstration credentials.

## 1. Prepare the controller and cluster

Install Python 3, Ansible, the Kubernetes Python client, PyYAML, and Jinja2 in your preferred isolated environment. For example:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install ansible kubernetes PyYAML Jinja2
ansible-galaxy collection install -r ansible/requirements.yml
oc config current-context
oc whoami
```

Confirm the context is the intended lab before continuing. Credentials belong in your local kubeconfig or secret store, never in the repository.

An administrator must install:

- RHBK Operator, watching `keycloak`.
- Red Hat build of OpenTelemetry Operator.
- Cluster Observability Operator, including the Perses CRDs and Monitoring UIPlugin.

Use the Red Hat catalog entries in OperatorHub and the installation instructions for your product versions. The deployment does not install or uninstall these Operators.

From the CLI, the following subscriptions use the namespaces OperatorHub recommends. The lab was validated with RHBK 26.6, Red Hat build of OpenTelemetry 0.158, and COO 1.5 on OpenShift 4.22. Confirm the channels for your cluster with `oc get packagemanifest rhbk-operator -n openshift-marketplace -o jsonpath='{.status.channels[*].name}'` (same for `opentelemetry-product` and `cluster-observability-operator`):

```bash
oc apply -f - <<'YAML'
apiVersion: v1
kind: Namespace
metadata: {name: keycloak}
---
apiVersion: operators.coreos.com/v1
kind: OperatorGroup
metadata: {name: keycloak, namespace: keycloak}
spec: {targetNamespaces: [keycloak]}
---
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata: {name: rhbk-operator, namespace: keycloak}
spec: {name: rhbk-operator, channel: stable-v26.6, source: redhat-operators, sourceNamespace: openshift-marketplace}
---
apiVersion: v1
kind: Namespace
metadata: {name: openshift-opentelemetry-operator}
---
apiVersion: operators.coreos.com/v1
kind: OperatorGroup
metadata: {name: openshift-opentelemetry-operator, namespace: openshift-opentelemetry-operator}
spec: {}
---
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata: {name: opentelemetry-product, namespace: openshift-opentelemetry-operator}
spec: {name: opentelemetry-product, channel: stable, source: redhat-operators, sourceNamespace: openshift-marketplace}
---
apiVersion: v1
kind: Namespace
metadata: {name: openshift-cluster-observability-operator}
---
apiVersion: operators.coreos.com/v1
kind: OperatorGroup
metadata: {name: openshift-cluster-observability-operator, namespace: openshift-cluster-observability-operator}
spec: {}
---
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata: {name: cluster-observability-operator, namespace: openshift-cluster-observability-operator}
spec: {name: cluster-observability-operator, channel: stable, source: redhat-operators, sourceNamespace: openshift-marketplace}
YAML
```

Wait until each ClusterServiceVersion reports `Succeeded`:

```bash
for ns in keycloak openshift-opentelemetry-operator openshift-cluster-observability-operator; do
  oc get csv -n "$ns" -o custom-columns=NAME:.metadata.name,PHASE:.status.phase
done
```

Check the API prerequisites:

```bash
oc get crd keycloaks.k8s.keycloak.org
oc get crd opentelemetrycollectors.opentelemetry.io
oc get crd uiplugins.observability.openshift.io persesdashboards.perses.dev
oc get storageclass
oc get nodes
```

The manifests request a 5 Gi PVC and 4 Gi memory for CPU inference. Account for other pods' requests, CPU availability, taints, quotas, and storage provisioning. The preflight memory check is a preliminary estimate; the scheduler remains authoritative.

## 2. Build and publish the application image

To use the prebuilt image, set `export TARGET_API_IMAGE=quay.io/alexonoliveira/target-api:ocp` and continue with section 3. The `ocp` tag is the OpenShift variant; the `k8s` tag in the same repository belongs to the Kind demo and does not fit this lab.

To build your own, choose a registry namespace you control. Set the following value to a real image reference, not the example:

```bash
export TARGET_API_IMAGE=quay.io/YOUR_ORGANIZATION/target-api:latest
podman login quay.io
podman build -t "$TARGET_API_IMAGE" -f target-api/Containerfile target-api
podman push "$TARGET_API_IMAGE"
```

Verify the cluster can pull it, using a public repository or a properly configured pull secret. Do not make credentials public.

The image includes OpenTelemetry dependencies. The deployment mounts the canonical application source from a ConfigMap; a source checksum changes the pod template when code changes. Changing Python dependencies still requires rebuilding and publishing the image.

A normal build can reuse cached layers. For a fresh dependency resolution, use `podman build --no-cache --pull=always` with the same remaining arguments. Mutable image tags and unpinned Python packages do not provide byte-for-byte reproducibility.

## 3. Configure local settings

Defaults live in `ansible/inventory/group_vars/all.yml`. Keep environment-specific overrides outside the repository and pass them with `-e @/path/to/settings.yml`. Do not commit passwords or tokens.

| Setting | Behavior |
|---|---|
| `target_api_image` | Reads `TARGET_API_IMAGE`; required for application deployment |
| `cluster_domain` | Discovered from the cluster when empty |
| `keycloak_hostname` | Defaults to the generated Keycloak Route hostname |
| `deployment_agent_secret`, `admin_agent_secret`, `target_api_client_secret` | Public demo defaults; replace for your isolated environment as needed |
| `mcp_audience` | Dedicated audience, default `target-api-mcp` |
| `mcp_resource_url` | Protected Route plus `/mcp` when empty |
| `mcp_allowed_origins` | Empty list rejects requests with an Origin header; local CLI requests do not send one |
| `hf_token` | Reads `HF_TOKEN`; optional for the public model download |
| `validate_certs` | Defaults to false for lab certificates; use true with a trusted certificate chain |
| `enable_user_workload_monitoring` | Merges `enableUserWorkload: true` into existing cluster monitoring settings |
| `wait_timeout`, `llm_wait_timeout` | Resource and model-download wait budgets |

Namespace names in the reference manifests and ownership inventory are fixed to `keycloak`, `agent-demo`, and `llm-serving`. Changing only `ns_*` is not a supported retargeting procedure; preflight rejects mismatches. A retargeted deployment requires updating the manifests, inventory, endpoint configuration, and verifiers together.

RHBK admin credentials are read from its generated Secret without printing them. A Hugging Face token can be supplied through your shell's secret-management workflow; no token is required in source files.

## 4. Deploy

```bash
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml
```

The playbook performs preflight ownership checks, creates missing namespaces without claiming existing ones, configures RHBK and the realm, deploys the REST/MCP application, deploys CPU inference, validates MCP discovery, and configures monitoring.

Expected end state: no failed tasks, both application deployments available, model server available, and Perses dashboard available.

```bash
ansible-playbook ansible/verify.yml -i ansible/inventory/hosts.yml
bash scripts/test-e2e.sh
```

Only a zero exit from the complete test runner establishes the tested demo behavior. Resource readiness alone is insufficient.

### Stepwise deployment

For a component-by-component walkthrough, use these commands **instead of** the full deploy command above. They use the same roles and ownership checks.

```bash
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml --tags namespaces
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml --tags keycloak
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml --tags target_api
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml --tags llm_server
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml --tags mcp_server
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml --tags monitoring
bash scripts/test-e2e.sh
```

The `mcp_server` tag configures and verifies the MCP interface on the demo application; it does not install another server or a community Kubernetes MCP chart. It includes its namespace, identity, and application prerequisites.

Shell entry points delegate to these playbooks:

```bash
bash scripts/setup-all.sh
bash scripts/setup-realm.sh
```

The second command is useful for reapplying identity settings, not an additional step required after a successful full deployment. Both accept Ansible options. The YAML files in `manifests/` are reference artifacts, not an ownership-safe replacement for the playbooks.

## 5. Monitoring and shared resources

The monitoring role preserves existing `cluster-monitoring-config` settings and merges only the user-workload monitoring switch. It creates the Monitoring UIPlugin and global datasource only when absent. Existing shared objects are used as configured; if they are incompatible, ask their administrator to reconcile them rather than relabeling or overwriting them.

The application sends OTLP to `otel-collector-collector.agent-demo.svc.cluster.local:4318`. The ServiceMonitor selects only the Collector's base Service and its `prometheus` port on 8889.

In the console, open **Observe > Dashboards (Perses)**, select **agent-demo**, and choose **AI Agent Security Monitor**. This is the console integration, not a standalone upstream Perses UI. [Red Hat documents this integration and datasource setup](https://docs.redhat.com/en/documentation/red_hat_openshift_cluster_observability_operator/1-latest/html/ui_plugins_for_red_hat_openshift_cluster_observability_operator/perses-dashboard).

Use [the metrics acceptance procedure](guide-validation-metrics.md) to check actual counter growth.

## 6. Reapply and cleanup

A reapply should converge without replacing unrelated resources:

```bash
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml
```

To remove the lab:

```bash
ansible-playbook ansible/cleanup.yml -i ansible/inventory/hosts.yml
```

Cleanup removes eligible resources carrying the lab ownership marker. It preserves foreign resources and namespaces with foreign or unreadable contents, keeps the Keycloak namespace, and does not remove Operators or the cluster. An existing shared monitoring configuration is not restored or deleted by cleanup; the enabled user-workload monitoring setting remains. A lab-created monitoring ConfigMap is removed only if it still contains exactly the setting created by the lab.

A legacy MCP Helm release is removed only when all inspected release records carry the lab marker. A mixed or foreign release is preserved. Do not add ownership labels to force deletion.

## 7. Full acceptance cycle

With the same prerequisites and local configuration, execute each command only after the previous command succeeds:

```bash
ansible-playbook ansible/cleanup.yml -i ansible/inventory/hosts.yml &&
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml &&
ansible-playbook ansible/deploy.yml -i ansible/inventory/hosts.yml &&
bash scripts/test-e2e.sh
```

This exercises cleanup, fresh deployment, a second convergent deployment, and nine scenarios plus metric acceptance. Compare application pod UIDs before and after the second deploy when checking that an unchanged configuration caused no rollout. Inspect preserved-resource messages; a successful cleanup is not permission to delete those resources manually.

If a command fails, diagnose it with [the troubleshooting guide](guide-troubleshooting.md), update the relevant configuration or automation, and repeat the full cycle. Do not treat an extra corrective command as a clean acceptance run.
