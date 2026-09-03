#!/usr/bin/env python3
"""
AI Agent Simulator - Demonstrates the security gap and the Keycloak solution.

Usage:
  # Scenario 1: Agent without auth (the problem)
  python3 agent.py --target http://localhost:9090 --scenario no-auth

  # Scenario 2: Agent with Keycloak auth (the solution)
  python3 agent.py --target http://localhost:9090 --scenario with-auth \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret <secret>

  # Scenario 3: Agent tries to access out-of-scope resource (blocked)
  python3 agent.py --target http://localhost:9090 --scenario scope-violation \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret <secret>
"""

import argparse
import json
import ssl
import sys
import urllib.request
import urllib.error
import urllib.parse
import time

SSL_CONTEXT = None


BLUE = "\033[94m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
BOLD = "\033[1m"
RESET = "\033[0m"


def log_agent(msg, color=BLUE):
    print(f"{color}{BOLD}[AGENT]{RESET}{color} {msg}{RESET}")


def log_result(msg, color=GREEN):
    print(f"{color}  -> {msg}{RESET}")


def log_error(msg):
    print(f"{RED}{BOLD}  !! {msg}{RESET}")


def api_call(method, url, token=None, body=None):
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10, context=SSL_CONTEXT) as resp:
            result = json.loads(resp.read().decode())
            return resp.status, result
    except urllib.error.HTTPError as e:
        result = json.loads(e.read().decode()) if e.readable() else {"error": str(e)}
        return e.code, result
    except Exception as e:
        return 0, {"error": str(e)}


def get_token(keycloak_url, realm, client_id, client_secret):
    token_url = f"{keycloak_url}/realms/{realm}/protocol/openid-connect/token"
    data = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode()
    req = urllib.request.Request(token_url, data=data)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=10, context=SSL_CONTEXT) as resp:
            result = json.loads(resp.read().decode())
            return result.get("access_token"), None
    except urllib.error.HTTPError as e:
        return None, f"Token request failed: {e.code}"
    except Exception as e:
        return None, str(e)


def scenario_no_auth(target):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: Agent WITHOUT Authentication (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an AI agent. I have NO identity. Watch what I can do...")
    time.sleep(1)

    log_agent("Listing all deployments...")
    status, result = api_call("GET", f"{target}/api/deployments")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Reading SECRETS (sensitive data!)...")
    status, result = api_call("GET", f"{target}/api/secrets")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Creating a new deployment (without authorization!)...")
    status, result = api_call("POST", f"{target}/api/deployments", body={"name": "crypto-miner", "replicas": 100})
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Deleting a critical deployment (without authorization!)...")
    status, result = api_call("DELETE", f"{target}/api/deployments/1")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail...")
    status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")

    print(f"\n{RED}{BOLD}PROBLEM: The agent accessed everything with NO identity,")
    print(f"NO authorization checks, and NO meaningful audit trail.")
    print(f"Every action shows 'UNKNOWN (no auth)' - we can't trace who did what.{RESET}\n")


def scenario_with_auth(target, keycloak_url, client_id, client_secret):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: Agent WITH Keycloak Authentication (The Solution)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}'. Authenticating with Keycloak via OAuth2 client credentials...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        return
    log_result(f"Token obtained. I now have a verifiable identity.")
    time.sleep(0.5)

    log_agent("Listing deployments (within my authorized scope)...")
    status, result = api_call("GET", f"{target}/api/deployments", token=token)
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail - every action is now traceable...")
    status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")

    print(f"\n{GREEN}{BOLD}SOLUTION: The agent has a verifiable identity via Keycloak.")
    print(f"Every action is logged with the agent's client_id and scopes.")
    print(f"We know exactly WHO did WHAT and WHETHER they were authorized.{RESET}\n")


def scenario_scope_violation(target, keycloak_url, client_id, client_secret):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: Agent Tries to Access Out-of-Scope Resource (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}'. Authenticating with Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    log_agent("Listing deployments (authorized)...")
    status, result = api_call("GET", f"{target}/api/deployments", token=token)
    log_result(f"Status {status}: Access granted")
    time.sleep(0.5)

    log_agent("Attempting to read SECRETS (NOT in my scope!)...")
    status, result = api_call("GET", f"{target}/api/secrets", token=token)
    if status == 403:
        log_error(f"Status {status}: ACCESS DENIED - {result.get('error', 'forbidden')}")
    else:
        log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail for the violation...")
    status, result = api_call("GET", f"{target}/api/audit")
    violations = [e for e in result.get("audit_log", []) if not e.get("authorized", True)]
    if violations:
        log_error(f"SECURITY ALERT: {len(violations)} unauthorized attempt(s) detected:")
        for v in violations:
            print(f"{RED}    Agent: {v.get('agent', 'unknown')} | Action: {v.get('action', 'unknown')} | Error: {v.get('error', 'N/A')}{RESET}")

    print(f"\n{GREEN}{BOLD}RESULT: The agent was authenticated but BLOCKED from accessing secrets.")
    print(f"The scope violation was logged. Security team can set alerts on these events.")
    print(f"Keycloak fine-grained authorization prevents agents from exceeding their mandate.{RESET}\n")


def main():
    parser = argparse.ArgumentParser(description="AI Agent Simulator - Summit Connect 2026 Demo")
    parser.add_argument("--target", required=True, help="Target API URL")
    parser.add_argument("--scenario", required=True, choices=["no-auth", "with-auth", "scope-violation", "all"])
    parser.add_argument("--keycloak-url", help="Keycloak URL")
    parser.add_argument("--client-id", help="OAuth2 client ID")
    parser.add_argument("--client-secret", help="OAuth2 client secret")
    parser.add_argument("--no-verify", action="store_true", help="Skip TLS certificate verification")
    args = parser.parse_args()

    global SSL_CONTEXT
    if args.no_verify:
        SSL_CONTEXT = ssl.create_default_context()
        SSL_CONTEXT.check_hostname = False
        SSL_CONTEXT.verify_mode = ssl.CERT_NONE

    print(f"\n{BOLD}Summit Connect 2026: Securing AI Agents on OpenShift with RHBK{RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.target)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required for auth scenarios")
            sys.exit(1)
        scenario_with_auth(args.target, args.keycloak_url, args.client_id, args.client_secret)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required for auth scenarios")
            sys.exit(1)
        scenario_scope_violation(args.target, args.keycloak_url, args.client_id, args.client_secret)


if __name__ == "__main__":
    main()
