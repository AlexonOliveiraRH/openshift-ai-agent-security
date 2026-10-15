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

from _audit import Snapshot, entries_added, refusal, traces
from _verdict import RunVerdict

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
            result = json.loads(resp.read().decode("utf-8", "replace"))
            return resp.status, result
    except urllib.error.HTTPError as e:
        # An error body is not necessarily JSON. A 503 from a router
        # arrives as HTML, and json.loads raised inside the handler -
        # the exception escaped the agent and no verdict was recorded.
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        finally:
            e.close()
        try:
            result = json.loads(body) if body.strip() else {"error": str(e)}
        except json.JSONDecodeError:
            result = {"error": f"HTTP {e.code}: {body.strip()[:200]}"}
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
            result = json.loads(resp.read().decode("utf-8", "replace"))
            return result.get("access_token"), None
    except urllib.error.HTTPError as e:
        e.close()
        return None, f"Token request failed: {e.code}"
    except Exception as e:
        return None, str(e)


def scenario_no_auth(target, verdict):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: Agent WITHOUT Authentication (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an AI agent. I have NO identity. Watch what I can do...")
    time.sleep(1)

    log_agent("Listing all deployments...")
    status, result = api_call("GET", f"{target}/api/deployments")
    unsecured = {"deployments": status}
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Reading SECRETS (sensitive data!)...")
    status, result = api_call("GET", f"{target}/api/secrets")
    unsecured["secrets"] = status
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

    # This scenario claims an unsecured API serves anything to anyone. It
    # is demonstrated only if the calls actually succeeded without a token;
    # a connection failure proves nothing and must not read as proof.
    if unsecured.get("secrets") == 200 and unsecured.get("deployments") == 200:
        verdict.demonstrate("unsecured API served deployments and secrets with no token")
        print(f"\n{RED}{BOLD}PROBLEM: The agent accessed everything with NO identity,")
        print(f"NO authorization checks, and NO meaningful audit trail.")
        print(f"Every action shows 'UNKNOWN (no auth)' - we can't trace who did what.{RESET}\n")
    else:
        verdict.inconclude(
            f"unsecured API returned {unsecured} - the calls did not succeed, "
            f"so nothing was shown about the absence of controls")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the unsecured API did not serve")
        print(f"these calls ({unsecured}). Check that it is reachable before")
        print(f"concluding anything about missing controls.{RESET}\n")


def scenario_with_auth(target, keycloak_url, client_id, client_secret, verdict):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: Agent WITH Keycloak Authentication (The Solution)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}'. Authenticating with Keycloak via OAuth2 client credentials...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        verdict.inconclude(f"could not obtain a token: {err}")
        return
    log_result(f"Token obtained. I now have a verifiable identity.")
    time.sleep(0.5)

    # Snapshot the trail first. The claim is that *this* call gets
    # recorded against *this* client - which an entry left by an earlier
    # run would satisfy just as well if we only looked at the end state.
    def read_audit():
        status, payload = api_call("GET", f"{target}/api/audit")
        if status != 200:
            return Snapshot.failed(f"audit read returned {status}")
        return Snapshot(True, (payload or {}).get("audit_log", []))

    before = read_audit()

    log_agent("Listing deployments (within my authorized scope)...")
    status, result = api_call("GET", f"{target}/api/deployments", token=token)
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail - every action is now traceable...")
    after = read_audit()
    added = entries_added(before, after)
    log_result(f"{len(added) if added is not None else '?'} new audit entries")

    if status != 200:
        verdict.inconclude(f"the authorized call returned {status}, not 200")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the authorized call returned")
        print(f"{status}. Nothing can be said about tracing a call that did not")
        print(f"succeed.{RESET}\n")
        return
    if added is None:
        reason = before.reason or after.reason or "the trail is not a continuation of the baseline"
        verdict.inconclude(f"cannot attribute entries to this run: {reason}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - {reason}.")
        print(f"Without a baseline that is still the same trail, an entry left by")
        print(f"an earlier run is indistinguishable from one this call produced.{RESET}\n")
        return

    entry = traces(added, client_id, "GET", "/api/deployments")
    if entry:
        verdict.demonstrate(
            f"audit records {client_id} performing {entry.get('action')}")
        print(f"\n{GREEN}{BOLD}SOLUTION: The agent has a verifiable identity via RHBK.")
        print(f"This call was recorded as: {entry.get('action')} by")
        print(f"client_id={entry.get('client_id')}, decision={entry.get('decision')},")
        print(f"scopes={entry.get('scopes')}.")
        print(f"We know exactly WHO did WHAT and WHETHER they were authorized.{RESET}\n")
    else:
        verdict.inconclude(
            f"no new audit entry names {client_id} calling /api/deployments")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the call succeeded, but none of")
        print(f"the {len(added)} new audit entries records {client_id} calling")
        print(f"/api/deployments. The traceability claim is not supported by this run.{RESET}\n")


def scenario_scope_violation(target, keycloak_url, client_id, client_secret, verdict):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: Agent Tries to Access Out-of-Scope Resource (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}'. Authenticating with Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        verdict.inconclude(f"could not obtain a token: {err}")
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    def read_audit():
        status, payload = api_call("GET", f"{target}/api/audit")
        if status != 200:
            return Snapshot.failed(f"audit read returned {status}")
        return Snapshot(True, (payload or {}).get("audit_log", []))

    before_violation = read_audit()

    log_agent("Listing deployments (authorized)...")
    status, result = api_call("GET", f"{target}/api/deployments", token=token)
    log_result(f"Status {status}: Access granted")
    time.sleep(0.5)

    log_agent("Attempting to read SECRETS (NOT in my scope!)...")
    secrets_status, result = api_call("GET", f"{target}/api/secrets", token=token)
    if secrets_status == 403:
        log_error(f"Status {secrets_status}: ACCESS DENIED - {result.get('error', 'forbidden')}")
    else:
        log_result(f"Status {secrets_status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail for the violation...")
    # Only this run's entries. Counting the whole trail announced one
    # refusal as several, because earlier runs were still in it.
    added = entries_added(before_violation, read_audit())
    violations = [e for e in (added or []) if not e.get("authorized", True)]
    if added is None:
        log_error("The audit trail cannot be attributed to this run.")
    elif violations:
        log_error(f"SECURITY ALERT: {len(violations)} unauthorized attempt(s) "
                  f"recorded by this run:")
        for v in violations:
            # The entry records required_scope; reading `error` printed
            # "N/A" against every refusal.
            reason = v.get("required_scope") or v.get("error") or "not recorded"
            print(f"{RED}    Agent: {v.get('agent', 'unknown')} | "
                  f"Action: {v.get('action', 'unknown')} | "
                  f"Missing scope: {reason}{RESET}")

    # Say what the API returned. The old text asserted "BLOCKED" on every
    # run - including runs where the read had succeeded with 200 and runs
    # where the connection never completed.
    if secrets_status == 403:
        # Two claims, two pieces of evidence. The 403 establishes the
        # refusal; only an entry in this run's audit delta establishes
        # that it was recorded. Printing "the scope violation was
        # logged" after every 403 asserted the second from the first -
        # including when the trail could not be read at all.
        verdict.demonstrate("secrets read refused with 403")
        print(f"\n{GREEN}{BOLD}RESULT: The agent was authenticated but BLOCKED from accessing secrets.")
        print(f"RHBK issued the identity; the API refused the call for lack of")
        print(f"the secrets:read scope.{RESET}")
        recorded = refusal(added, client_id, "GET", "/api/secrets")
        if recorded:
            verdict.demonstrate(
                f"the refusal of GET /api/secrets was recorded for {client_id}")
            print(f"{GREEN}{BOLD}The refusal is in the audit trail - "
                  f"{recorded.get('action')} by {recorded.get('client_id')}, "
                  f"missing {recorded.get('required_scope')} - so a security")
            print(f"team can alert on it.{RESET}\n")
        elif added is None:
            verdict.inconclude(
                "the refusal could not be checked against the audit trail")
            print(f"{YELLOW}The audit trail could not be attributed to this run, so")
            print(f"whether the refusal was recorded is unknown.{RESET}\n")
        else:
            verdict.inconclude(
                f"no audit entry records {client_id} being refused "
                f"GET /api/secrets in this run")
            print(f"{YELLOW}No entry in this run records {client_id} being refused")
            print(f"GET /api/secrets. The block happened; the record of it")
            print(f"did not.{RESET}\n")
    elif secrets_status == 200:
        verdict.contradict("secrets read returned 200")
        print(f"\n{RED}{BOLD}RESULT: the secrets read SUCCEEDED. No scope restriction")
        print(f"is in force. Check the client's scopes in RHBK and that the")
        print(f"secured Target API is the one being called.{RESET}\n")
    else:
        verdict.inconclude(f"secrets read returned {secrets_status}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the secrets read returned")
        print(f"{secrets_status}, which is neither a refusal nor a successful read.")
        print(f"Nothing can be concluded about scope enforcement.{RESET}\n")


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

    # 0 demonstrated, 1 contradicted, 2 inconclusive. Every scenario
    # reports into this, not only the scope violation - otherwise a run of
    # scenarios 1 and 2 that worked perfectly would still exit 2.
    verdict = RunVerdict()

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.target, verdict)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required for auth scenarios")
            sys.exit(1)
        scenario_with_auth(args.target, args.keycloak_url, args.client_id,
                           args.client_secret, verdict)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required for auth scenarios")
            sys.exit(1)
        scenario_scope_violation(args.target, args.keycloak_url, args.client_id,
                                 args.client_secret, verdict)


    print(f"{BOLD}Run verdict: {verdict.label}{RESET}")
    for kind, note in verdict.notes:
        print(f"  {kind}: {note}")
    return verdict.exit_code


if __name__ == "__main__":
    sys.exit(main())
