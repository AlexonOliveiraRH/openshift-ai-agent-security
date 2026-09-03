# Troubleshooting Guide

## Summit Connect 2026 - Known Issues and Fixes

This guide documents all issues encountered during the lab setup and their
solutions. Each issue includes symptoms, root cause, and the fix.

---

## Token Introspection Returns `active: false`

### Symptoms

- Agent gets a token from Keycloak successfully
- When the Target API introspects the token, it returns `{"active": false}`
- Agent receives `401 Unauthorized` with "Token is not active"
- This happens only when the agent obtains the token via the external HTTPS
  route but the Target API introspects via the internal HTTP service URL

### Root Cause

Keycloak derives the token issuer (`iss` claim) from the URL used to
request the token. When the agent uses the external Route
(`https://keycloak-keycloak.apps.example.com:443`), the issuer in the token is:

```
https://keycloak-keycloak.apps.example.com/realms/agents
```

But when the Target API calls the internal introspection endpoint
(`http://keycloak-service.keycloak.svc:8080`), Keycloak sees the request
as coming from `http://keycloak-service.keycloak.svc:8080` and expects
the issuer to match. Since they differ, Keycloak marks the token as
`active: false`.

### Fix

Add `X-Forwarded-Proto` and `X-Forwarded-Host` headers to the introspection
request so Keycloak reconstructs the correct issuer:

```python
# In app.py verify_token():
if KEYCLOAK_FRONTEND_HOSTNAME:
    req.add_header("X-Forwarded-Proto", "https")
    req.add_header("X-Forwarded-Host", KEYCLOAK_FRONTEND_HOSTNAME)
```

This works because the Keycloak CR has `proxy.headers: xforwarded` configured,
which tells Keycloak to trust forwarded headers for issuer derivation.

The `KEYCLOAK_FRONTEND_HOSTNAME` environment variable is set in the Target API
deployment to the external Keycloak Route hostname (without the `https://` prefix).

### Verification

```bash
# Get a token via external URL
TOKEN=$(curl -sk -X POST "$KEYCLOAK_URL/realms/agents/protocol/openid-connect/token" \
  -d "grant_type=client_credentials&client_id=deployment-agent&client_secret=deployment-agent-secret" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# Test secured endpoint
curl -sk "$SECURED_URL/api/deployments" -H "Authorization: Bearer $TOKEN"
# Should return deployments, not "Token is not active"
```

---

## HuggingFace Model Download Fails

### Symptom 1: 401 Unauthorized

The init container fails with HTTP 401 when downloading the model.

**Root cause**: The model repository requires authentication.

**Fix**: Create the HuggingFace token secret:

```bash
oc create secret generic hf-token --from-literal=token=$HF_TOKEN -n llm-serving
```

Ensure the init container uses the token in the Authorization header:

```bash
curl -L -H "Authorization: Bearer $(cat /tmp/hf-token/token)" -o /models/model.gguf "$MODEL_URL"
```

### Symptom 2: 404 Not Found

The download URL returns 404.

**Root cause**: Wrong repository or filename. The correct path for Granite
4.2 3B Q4_K_M from bartowski is:

```
https://huggingface.co/bartowski/granite-4.2-3b-GGUF/resolve/main/granite-4.2-3b-Q4_K_M.gguf
```

Common mistakes:
- Using `granite-4.2-3b-instruct-GGUF` (wrong repo name)
- Using `granite-4.2-3b` without the `-GGUF` suffix

### Symptom 3: Download hangs or fails on UBI-minimal

**Root cause**: `ubi-minimal` uses `microdnf` which may fail to install
`curl` due to yum cache issues.

**Fix**: Use `registry.access.redhat.com/ubi9:latest` (full UBI9) instead of
`ubi-minimal` for the init container.

---

## PVC Multi-Attach Error

### Symptoms

```
Warning  FailedAttachVolume  Multi-Attach error for volume "pvc-xxx"
Volume is already exclusively attached to one node
```

### Root Cause

The old ReplicaSet still has a pod running that holds the PVC. The new
pod cannot attach the volume because it's ReadWriteOnce (RWO).

### Fix

```bash
# Scale down old ReplicaSet
oc get rs -n llm-serving
oc scale rs/<old-replicaset-name> --replicas=0 -n llm-serving

# If needed, force-delete the old pod
oc delete pod <old-pod-name> -n llm-serving --force --grace-period=0

# Verify new pod starts
oc get pods -n llm-serving -w
```

---

## Perses Dashboard Not Visible in OpenShift Console

### Symptoms

- No "Dashboards (Perses)" option under Observe in the OpenShift console
- Or the dashboard list is empty

### Root Cause

The UIPlugin must use `type: Monitoring` (not `type: Dashboards`). The
`Monitoring` type is GA and automatically provisions the Perses server in
the `openshift-operators` namespace. The `Dashboards` type is a separate
feature with different behavior.

### Fix

1. Verify the UIPlugin is correct:

```bash
oc get uiplugin monitoring -o yaml
# Should show: type: Monitoring, monitoring.perses.enabled: true
# Annotation should show: api-support: GeneralAvailability
```

2. Check the Perses server pod (runs in `openshift-operators`, not in your
   application namespace):

```bash
oc get pods -n openshift-operators -l app.kubernetes.io/name=perses
# Should show: perses-0   Running
```

3. Check the PersesGlobalDatasource status:

```bash
oc get persesglobaldatasource thanos-querier-global-datasource \
  -o jsonpath='{.status.conditions[?(@.type=="Available")].message}'
# Should show: "GlobalDatasource (thanos-querier-global-datasource) created successfully"
```

4. Check the PersesDashboard status:

```bash
oc get persesdashboard agent-security -n agent-demo \
  -o jsonpath='{.status.conditions[?(@.type=="Available")].message}'
# Should show: "Dashboard (agent-security) created successfully"
```

5. If everything shows Available but the dashboard is not visible, do a hard
   refresh of the console (Ctrl+Shift+R).

### Common Mistakes

- Using `UIPlugin type: Dashboards` instead of `type: Monitoring` - the
  `Dashboards` type has different behavior and does not create the Perses
  server automatically
- Looking for the Perses pod in the application namespace (`agent-demo`) -
  the COO deploys Perses in `openshift-operators`
- Using `PersesDatasource` (namespace-scoped) instead of
  `PersesGlobalDatasource` (cluster-scoped) for the Thanos Querier

---

## MCP Server Route Points to Wrong Service

### Symptoms

The MCP Server route returns 503 or connection refused.

### Root Cause

When creating the route manually, the service name may not match the
Helm-generated service name. The Helm chart typically creates a service
named `mcp-server-kubernetes-mcp-server` (prefixed with the release name).

### Fix

```bash
# Find the correct service name
oc get svc -n mcp-server

# Delete and recreate the route with the correct service
oc delete route mcp-server -n mcp-server
SVC_NAME=$(oc get svc -n mcp-server -o jsonpath='{.items[0].metadata.name}')
oc create route edge mcp-server --service=$SVC_NAME -n mcp-server

# Verify
oc get route mcp-server -n mcp-server
```

---

## Keycloak Pod Not Ready

### Symptoms

The Keycloak pod stays in `0/1 Running` or `CrashLoopBackOff`.

### Possible Causes

1. **PostgreSQL not ready**: The RHBK operator deploys PostgreSQL as a
   dependency. Wait for the PostgreSQL pod to be ready first.

   ```bash
   oc get pods -n keycloak -l app=postgresql-db
   ```

2. **Readiness probe failing**: The readiness probe hits `/realms/master`
   which requires Keycloak to be fully initialized.

   ```bash
   oc describe pod -n keycloak -l app=keycloak
   # Check Events section for probe failure details
   ```

3. **Insufficient resources**: Keycloak requires ~512Mi-1Gi RAM.

   ```bash
   oc describe node | grep -A5 "Allocated resources"
   ```

### Fix

Wait for PostgreSQL first, then check Keycloak logs:

```bash
oc logs -n keycloak -l app=keycloak --tail=50
```

If the Keycloak CR is stuck, delete and recreate:

```bash
oc delete keycloak keycloak -n keycloak
oc apply -f manifests/02-keycloak.yaml -n keycloak
```

---

## LLM Slow Inference

### Symptoms

LLM responses take 10-30 seconds. The agent scripts appear to hang.

### Root Cause

This is expected behavior. The llama.cpp server runs on CPU (Intel Xeon
Silver 4314) without GPU acceleration. Granite 4.2 3B Q4_K_M achieves
approximately:

- **Prompt evaluation**: ~85 tokens/sec
- **Token generation**: ~14.6 tokens/sec
- **Typical response (50-100 tokens)**: 5-10 seconds

### Mitigation

- This performance is adequate for a 20-minute demo
- Use shorter prompts and lower `max_tokens` (300 is sufficient)
- Pre-warm the model by sending a test request before the demo
- If too slow, fall back to `agent.py` which uses pre-scripted scenarios
  (no LLM dependency)

### Pre-warm Command

```bash
curl -sk "$LLM_URL/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"hello"}],"max_tokens":5}'
```

---

## SSL Certificate Verification Errors

### Symptoms

```
ssl.SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED]
```

### Root Cause

OpenShift Routes use edge TLS termination with self-signed or internal CA
certificates. The agent scripts cannot verify these certificates by default.

### Fix

Pass the `--no-verify` flag to all agent scripts:

```bash
python3 agent/llm_agent.py --target "$SECURED_URL" --scenario with-auth \
  --keycloak-url "$KEYCLOAK_URL" --client-id deployment-agent \
  --client-secret "$DEPLOY_SECRET" --no-verify
```

For programmatic use, this sets:

```python
ssl_context = ssl.create_default_context()
ssl_context.check_hostname = False
ssl_context.verify_mode = ssl.CERT_NONE
```

> **Note**: This is acceptable for a demo environment. In production,
> configure proper TLS certificates and CA bundles.

---

## Client Credentials Mismatch

### Symptoms

Token request returns 401 or "Invalid client credentials".

### Root Cause

The client secret configured in the `setup-realm.sh` script may not
match the secret used in the agent command. This can happen if:

1. The realm was configured multiple times (secrets regenerated)
2. A different script was used to configure the realm

### Fix

Query the actual client secrets from Keycloak:

```bash
ADMIN_TOKEN=$(curl -sk -X POST "$KEYCLOAK_URL/realms/master/protocol/openid-connect/token" \
  -d "grant_type=password&client_id=admin-cli&username=$ADMIN_USER&password=$ADMIN_PASS" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# Get deployment-agent secret
CLIENT_ID=$(curl -sk "$KEYCLOAK_URL/admin/realms/agents/clients" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  | python3 -c "import sys,json; print(next(c['id'] for c in json.load(sys.stdin) if c['clientId']=='deployment-agent'))")

curl -sk "$KEYCLOAK_URL/admin/realms/agents/clients/$CLIENT_ID/client-secret" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  | python3 -c "import sys,json; print('Secret:', json.load(sys.stdin)['value'])"
```

---

## OpenShift Internal Registry "Removed"

### Symptoms

BuildConfig fails with `InvalidOutputReference` or pushing to the internal
registry fails.

### Root Cause

The internal image registry may be in `Removed` management state (common
in clusters without default storage).

### Fix

Enable the internal registry with emptyDir storage (for demo purposes):

```bash
oc patch configs.imageregistry.operator.openshift.io cluster \
  --type merge \
  --patch '{"spec":{"managementState":"Managed","storage":{"emptyDir":{}}}}'
```

> **Note**: emptyDir storage is ephemeral. Images are lost on registry pod
> restart. For the demo, we use pre-built images from Quay.io with ConfigMap
> code overrides, making the internal registry optional.
