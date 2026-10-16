#!/bin/bash
# Execute one or all scenarios; preserve the agents' evidence-based exit codes.
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_DIR="$SCRIPT_DIR/../agent"
AGENT_TYPE=simple
SCENARIO=all
INTERACTIVE=true
for arg in "$@"; do
  case "$arg" in
    --simple|--llm|--mcp) AGENT_TYPE="${arg#--}" ;;
    --non-interactive) INTERACTIVE=false ;;
    1|2|3|all) SCENARIO="$arg" ;;
    -h|--help) echo "Usage: demo.sh [--simple|--llm|--mcp] [1|2|3|all] [--non-interactive]"; exit 0 ;;
    *) echo "Unknown argument: $arg" >&2; exit 2 ;;
  esac
done
CLUSTER_DOMAIN="${CLUSTER_DOMAIN:-$(oc get ingresses.config cluster -o jsonpath='{.spec.domain}')}"
[ -n "$CLUSTER_DOMAIN" ] || { echo "Cannot determine cluster domain" >&2; exit 2; }
TARGET_UNSECURED="${TARGET_UNSECURED:-https://target-api-unsecured-agent-demo.${CLUSTER_DOMAIN}}"
TARGET_SECURED="${TARGET_SECURED:-https://target-api-secured-agent-demo.${CLUSTER_DOMAIN}}"
KEYCLOAK_URL="${KEYCLOAK_URL:-https://keycloak-keycloak.${CLUSTER_DOMAIN}}"
LLM_URL="${LLM_URL:-https://llm-server-llm-serving.${CLUSTER_DOMAIN}}"
CLIENT_ID="${CLIENT_ID:-deployment-agent}"
CLIENT_SECRET="${CLIENT_SECRET:-deployment-agent-secret}"
TLS_ARGS=()
if [ "${VALIDATE_CERTS:-false}" = false ]; then TLS_ARGS=(--no-verify); fi
WORST=0
for number in 1 2 3; do
  [[ "$SCENARIO" = all || "$SCENARIO" = "$number" ]] || continue
  case "$number" in
    1) name=no-auth; target="$TARGET_UNSECURED" ;;
    2) name=with-auth; target="$TARGET_SECURED" ;;
    3) name=scope-violation; target="$TARGET_SECURED" ;;
  esac
  args=(--scenario "$name" --realm "${KEYCLOAK_REALM:-agents}" "${TLS_ARGS[@]}")
  if [ "$number" != 1 ]; then
    args+=(--keycloak-url "$KEYCLOAK_URL" --client-id "$CLIENT_ID" --client-secret "$CLIENT_SECRET")
  fi
  case "$AGENT_TYPE" in
    simple) file=agent.py; args+=(--target "$target") ;;
    llm) file=llm_agent.py; args+=(--target "$target" --llm-url "$LLM_URL") ;;
    mcp) file=mcp_llm_agent.py; args+=(--mcp-url "${target%/}/mcp" --llm-url "$LLM_URL") ;;
  esac
  echo "Scenario $number: $name ($AGENT_TYPE)"
  python3 "$AGENT_DIR/$file" "${args[@]}"
  code=$?
  if [ "$code" -eq 1 ]; then WORST=1
  elif [ "$code" -ne 0 ] && [ "$WORST" -eq 0 ]; then WORST=2; fi
  if [ "$SCENARIO" = all ] && [ "$number" != 3 ] && [ "$INTERACTIVE" = true ]; then
    read -r -p "Press Enter for the next scenario..." || {
      if [ "$WORST" -ne 1 ]; then WORST=2; fi
      break
    }
  fi
done
if [ "$WORST" -eq 0 ]; then
  echo "Demo complete."
elif [ "$WORST" -eq 1 ]; then
  echo "An agent reported CONTRADICTED." >&2
else
  echo "An agent reported INCONCLUSIVE." >&2
fi
exit "$WORST"
