#!/usr/bin/env python3
"""Verify real MCP initialization, version negotiation, and tool discovery."""
import argparse
import os
from pathlib import Path
import ssl
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))
import mcp_llm_agent as mcp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target')
    parser.add_argument('--keycloak-url')
    parser.add_argument('--realm', default=os.environ.get('KEYCLOAK_REALM', 'agents'))
    parser.add_argument('--unsecured', action='store_true')
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument('--no-verify', action='store_true')
    tls.add_argument('--verify-tls', action='store_true')
    args = parser.parse_args()
    if not args.target or (not args.unsecured and not args.keycloak_url):
        domain = os.environ.get('CLUSTER_DOMAIN') or subprocess.check_output(
            ['oc', 'get', 'ingresses.config', 'cluster', '-o', 'jsonpath={.spec.domain}'], text=True).strip()
        args.target = args.target or f'https://target-api-secured-agent-demo.{domain}'
        args.keycloak_url = args.keycloak_url or f'https://keycloak-keycloak.{domain}'
    if args.no_verify:
        mcp.SSL_CONTEXT = ssl._create_unverified_context()
    token = None
    if not args.unsecured:
        _, error = mcp.MCPClient(args.target).initialize()
        if error != 'HTTP 401':
            print('FAIL: the protected endpoint did not challenge a missing token', file=sys.stderr)
            return 1
        token, error = mcp.get_token(args.keycloak_url, args.realm,
            os.environ.get('CLIENT_ID', 'deployment-agent'),
            os.environ.get('CLIENT_SECRET', 'deployment-agent-secret'))
        if error:
            print(f'FAIL: {error}', file=sys.stderr)
            return 1
    client = mcp.MCPClient(args.target, token)
    _, error = client.initialize()
    if error:
        print(f'FAIL: MCP initialization: {error}', file=sys.stderr)
        return 1
    tools, error = client.list_tools()
    if error or {t['name'] for t in tools} != {'list_deployments', 'list_secrets', 'get_audit_log'}:
        print(f'FAIL: MCP tool discovery: {error or "unexpected tool catalog"}', file=sys.stderr)
        return 1
    print('PASS: MCP version negotiated and demonstration tools discovered.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
