#!/bin/bash
# Configures RHBK realm, clients, and scopes for the AI agent demo.
# Run this after RHBK is ready on OpenShift.
#
# Environment variables:
#   KEYCLOAK_URL  - Keycloak external URL (default: auto-detect from route)
#   ADMIN_USER    - Admin username (default: auto-detect from secret)
#   ADMIN_PASS    - Admin password (default: auto-detect from secret)

set -euo pipefail

if [ -z "${KEYCLOAK_URL:-}" ]; then
  KEYCLOAK_ROUTE=$(oc get route -n keycloak -o jsonpath='{.items[0].spec.host}' 2>/dev/null)
  KEYCLOAK_URL="https://$KEYCLOAK_ROUTE"
fi

if [ -z "${ADMIN_USER:-}" ]; then
  ADMIN_USER=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.username}' 2>/dev/null | base64 -d || echo "temp-admin")
fi

if [ -z "${ADMIN_PASS:-}" ]; then
  ADMIN_PASS=$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' 2>/dev/null | base64 -d)
fi

echo "Configuring RHBK at ${KEYCLOAK_URL}..."

# Get admin token
ADMIN_TOKEN=$(curl -sk -X POST "${KEYCLOAK_URL}/realms/master/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=${ADMIN_USER}" \
  -d "password=${ADMIN_PASS}" \
  -d "grant_type=password" \
  -d "client_id=admin-cli" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

if [ -z "$ADMIN_TOKEN" ]; then
  echo "ERROR: Failed to get admin token. Is RHBK running?"
  exit 1
fi

echo "Admin token obtained."

# Create 'agents' realm
echo "Creating 'agents' realm..."
curl -sk -X POST "${KEYCLOAK_URL}/admin/realms" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "realm": "agents",
    "enabled": true,
    "displayName": "AI Agents Realm"
  }' -o /dev/null -w "%{http_code}\n"

# Create client scopes
for SCOPE in "deployments:read" "deployments:write" "secrets:read" "secrets:write"; do
  echo "Creating client scope: ${SCOPE}..."
  curl -sk -X POST "${KEYCLOAK_URL}/admin/realms/agents/client-scopes" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -H "Content-Type: application/json" \
    -d "{
      \"name\": \"${SCOPE}\",
      \"description\": \"Allows ${SCOPE} operations\",
      \"protocol\": \"openid-connect\",
      \"attributes\": {
        \"include.in.token.scope\": \"true\",
        \"display.on.consent.screen\": \"true\"
      }
    }" -o /dev/null -w "%{http_code}\n"
done

# Get scope IDs
echo "Retrieving scope IDs..."
SCOPES_JSON=$(curl -sk "${KEYCLOAK_URL}/admin/realms/agents/client-scopes" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}")

get_scope_id() {
  echo "$SCOPES_JSON" | python3 -c "import sys,json; scopes=json.load(sys.stdin); print(next((s['id'] for s in scopes if s['name']=='$1'), ''))"
}

DEPLOY_READ_ID=$(get_scope_id "deployments:read")
DEPLOY_WRITE_ID=$(get_scope_id "deployments:write")
SECRETS_READ_ID=$(get_scope_id "secrets:read")
SECRETS_WRITE_ID=$(get_scope_id "secrets:write")

# Create 'target-api' client (resource server for token introspection)
echo "Creating 'target-api' client (resource server)..."
curl -sk -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "clientId": "target-api",
    "name": "Target API Resource Server",
    "description": "Resource server that validates agent tokens via introspection",
    "enabled": true,
    "clientAuthenticatorType": "client-secret",
    "secret": "target-api-secret",
    "serviceAccountsEnabled": false,
    "directAccessGrantsEnabled": false,
    "publicClient": false,
    "protocol": "openid-connect"
  }' -o /dev/null -w "%{http_code}\n"

# Create 'deployment-agent' client (limited scope: deployments only)
echo "Creating 'deployment-agent' client (limited scope)..."
curl -sk -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "clientId": "deployment-agent",
    "name": "Deployment Agent",
    "description": "AI agent authorized for deployment operations only",
    "enabled": true,
    "clientAuthenticatorType": "client-secret",
    "secret": "deployment-agent-secret",
    "serviceAccountsEnabled": true,
    "directAccessGrantsEnabled": false,
    "publicClient": false,
    "protocol": "openid-connect",
    "defaultClientScopes": [],
    "optionalClientScopes": []
  }' -o /dev/null -w "%{http_code}\n"

# Create 'admin-agent' client (full scope: everything)
echo "Creating 'admin-agent' client (full scope)..."
curl -sk -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "clientId": "admin-agent",
    "name": "Admin Agent",
    "description": "AI agent with full administrative access",
    "enabled": true,
    "clientAuthenticatorType": "client-secret",
    "secret": "admin-agent-secret",
    "serviceAccountsEnabled": true,
    "directAccessGrantsEnabled": false,
    "publicClient": false,
    "protocol": "openid-connect",
    "defaultClientScopes": [],
    "optionalClientScopes": []
  }' -o /dev/null -w "%{http_code}\n"

# Get client IDs
CLIENTS_JSON=$(curl -sk "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}")

get_client_id() {
  echo "$CLIENTS_JSON" | python3 -c "import sys,json; clients=json.load(sys.stdin); print(next((c['id'] for c in clients if c['clientId']=='$1'), ''))"
}

DEPLOY_AGENT_ID=$(get_client_id "deployment-agent")
ADMIN_AGENT_ID=$(get_client_id "admin-agent")

# Assign scopes to deployment-agent (only deployments:read and deployments:write)
echo "Assigning scopes to deployment-agent..."
for SCOPE_ID in "$DEPLOY_READ_ID" "$DEPLOY_WRITE_ID"; do
  curl -sk -X PUT "${KEYCLOAK_URL}/admin/realms/agents/clients/${DEPLOY_AGENT_ID}/default-client-scopes/${SCOPE_ID}" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -o /dev/null -w "%{http_code}\n"
done

# Assign ALL scopes to admin-agent
echo "Assigning scopes to admin-agent..."
for SCOPE_ID in "$DEPLOY_READ_ID" "$DEPLOY_WRITE_ID" "$SECRETS_READ_ID" "$SECRETS_WRITE_ID"; do
  curl -sk -X PUT "${KEYCLOAK_URL}/admin/realms/agents/clients/${ADMIN_AGENT_ID}/default-client-scopes/${SCOPE_ID}" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -o /dev/null -w "%{http_code}\n"
done

# Add audience protocol mapper to agent clients
echo "Adding audience mapper to deployment-agent..."
curl -sk -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients/${DEPLOY_AGENT_ID}/protocol-mappers/models" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "target-api-audience",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-audience-mapper",
    "config": {
      "included.client.audience": "target-api",
      "id.token.claim": "false",
      "access.token.claim": "true"
    }
  }' -o /dev/null -w "%{http_code}\n"

echo "Adding audience mapper to admin-agent..."
curl -sk -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients/${ADMIN_AGENT_ID}/protocol-mappers/models" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "target-api-audience",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-audience-mapper",
    "config": {
      "included.client.audience": "target-api",
      "id.token.claim": "false",
      "access.token.claim": "true"
    }
  }' -o /dev/null -w "%{http_code}\n"

echo ""
echo "=========================================="
echo " RHBK Realm Setup Complete!"
echo "=========================================="
echo ""
echo "Realm: agents"
echo ""
echo "Clients:"
echo "  1. deployment-agent"
echo "     Secret: deployment-agent-secret"
echo "     Scopes: deployments:read, deployments:write"
echo "     (CANNOT access secrets)"
echo ""
echo "  2. admin-agent"
echo "     Secret: admin-agent-secret"
echo "     Scopes: deployments:read, deployments:write, secrets:read, secrets:write"
echo "     (full access)"
echo ""
echo "  3. target-api"
echo "     Secret: target-api-secret"
echo "     (resource server for token introspection)"
echo ""
echo "RHBK Admin Console: ${KEYCLOAK_URL}/admin"
echo "=========================================="
