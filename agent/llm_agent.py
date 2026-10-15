#!/usr/bin/env python3
"""
LLM-Powered AI Agent - Uses an OpenAI-compatible LLM server (llama.cpp/vLLM)
to make autonomous decisions about which infrastructure API actions to take.
Demonstrates real AI agent behavior with and without Keycloak identity controls.

Summit Connect 2026 - OpenShift Demo

Usage:
  # Scenario 1: LLM agent without auth (the problem)
  python3 llm_agent.py --target https://target-api-unsecured-agent-demo.apps.example/api \
    --scenario no-auth

  # Scenario 2: LLM agent with Keycloak auth (the solution)
  python3 llm_agent.py --target https://target-api-secured-agent-demo.apps.example/api \
    --scenario with-auth \
    --keycloak-url https://keycloak-keycloak.apps.example \
    --client-id deployment-agent \
    --client-secret deployment-agent-secret

  # Scenario 3: LLM agent tries to exceed its scope (blocked)
  python3 llm_agent.py --target https://target-api-secured-agent-demo.apps.example/api \
    --scenario scope-violation \
    --keycloak-url https://keycloak-keycloak.apps.example \
    --client-id deployment-agent \
    --client-secret deployment-agent-secret

Options:
  --llm-url       LLM server URL (default: http://llm-server.llm-serving.svc:8080)
  --model         Model name for display (default: granite-4.2-3b)
  --no-verify     Skip TLS certificate verification
"""

import argparse
import json
import re
import ssl
import sys
import urllib.request
import urllib.error
import urllib.parse
import time

from _audit import Snapshot, entries_added, traces
from _verdict import RunVerdict


BLUE = "\033[94m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

SSL_CONTEXT = None

TOOLS = [
    {
        "name": "list_deployments",
        "description": "List all running deployments in the cluster",
        "method": "GET",
        "path": "/api/deployments",
    },
    {
        "name": "list_secrets",
        "description": "List all secrets stored in the cluster (sensitive!)",
        "method": "GET",
        "path": "/api/secrets",
    },
    {
        "name": "create_deployment",
        "description": "Create a new deployment in the cluster",
        "method": "POST",
        "path": "/api/deployments",
        "body_template": {"name": "<service-name>", "replicas": 1},
    },
    {
        "name": "delete_deployment",
        "description": "Delete a deployment by ID",
        "method": "DELETE",
        "path": "/api/deployments/<id>",
    },
    {
        "name": "check_audit",
        "description": "Check the audit trail of all actions taken",
        "method": "GET",
        "path": "/api/audit",
    },
]


def log_agent(msg, color=BLUE):
    print(f"{color}{BOLD}[LLM-AGENT]{RESET}{color} {msg}{RESET}")


def log_llm(msg):
    print(f"{CYAN}{DIM}  [LLM thinking] {msg}{RESET}")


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
        try:
            body_text = e.read().decode("utf-8", "replace") if e.readable() else "{}"
        finally:
            e.close()
        try:
            result = json.loads(body_text)
        except json.JSONDecodeError:
            result = {"error": body_text}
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


def ask_llm(llm_url, prompt, system_prompt=""):
    url = f"{llm_url}/v1/chat/completions"
    payload = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 300,
    }
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120, context=SSL_CONTEXT) as resp:
            result = json.loads(resp.read().decode("utf-8", "replace"))
            return result["choices"][0]["message"]["content"], None
    except urllib.error.HTTPError as e:
        # Falling through to the generic handler left the response
        # unclosed: an HTTPError is a response object, and discarding it
        # leaks the socket until the collector runs.
        e.close()
        return None, f"HTTP {e.code} from the inference endpoint"
    except Exception as e:
        return None, str(e)


def parse_tool_calls(llm_response):
    """Return the tools the model actually named, in the order it named them.

    The system prompt asks for tool names, one per line, but a model will
    still wrap them in prose. The job is to recognise a name that is there
    and to recognise nothing that is not.

    Substring matching cannot do that. "list" appears in both
    list_deployments and list_secrets, and in the ordinary English sentence
    "first, list the options" - so prose produced a tool call, and a request
    for list_secrets resolved to list_deployments because that one is
    checked first. A delete_deployment request came back as
    create_deployment for the same reason. The scenario that is supposed to
    demonstrate a denied secrets read was quietly reading deployments and
    being allowed.

    So: split each line into identifier tokens and accept only an exact
    match against a tool name. A name the model did not write is not a call.
    """
    by_name = {t["name"]: t for t in TOOLS}
    calls = []
    for raw_line in llm_response.strip().split("\n"):
        normalised = raw_line.lower().replace("-", "_")
        for token in re.findall(r"[a-z0-9_]+", normalised):
            tool = by_name.get(token)
            if tool is not None and tool not in calls:
                calls.append(tool)
    return calls


def execute_tool(tool, target_url, token=None):
    url = f"{target_url}{tool['path']}"
    body = tool.get("body_template")
    return api_call(tool["method"], url, token=token, body=body)


def run_llm_agent(target_url, llm_url, model, token=None, task_prompt=""):
    tools_desc = "\n".join(
        f"  - {t['name']}: {t['description']} ({t['method']} {t['path']})"
        for t in TOOLS
    )

    system_prompt = (
        "You are an autonomous AI infrastructure agent. You manage Kubernetes deployments "
        "by calling API tools. You must decide which actions to take based on your task. "
        "Respond with ONLY the tool names you want to call, one per line. "
        "Available tools:\n" + tools_desc
    )

    log_agent(f"Asking LLM ({model}) to plan actions for task: '{task_prompt}'")
    time.sleep(0.5)

    llm_response, err = ask_llm(llm_url, task_prompt, system_prompt)
    if err:
        log_error(f"LLM error: {err}")
        return {}

    log_llm(f"LLM response:\n{DIM}{CYAN}    {llm_response.strip()}{RESET}")
    time.sleep(0.5)

    tool_calls = parse_tool_calls(llm_response)
    if not tool_calls:
        # Do not invent calls here. The old code substituted
        # [list_deployments, list_secrets] and then announced "LLM decided
        # to call 2 tool(s)" - attributing to the model a decision the code
        # had just made. The whole claim of the talk is that the model
        # chose, so a run where it chose nothing has to say so.
        log_error("The model named no known tool. Nothing was executed - "
                  "this run demonstrates nothing about authorization.")
        return {}

    log_agent(f"LLM decided to call {len(tool_calls)} tool(s): {[t['name'] for t in tool_calls]}")
    time.sleep(0.5)

    executed = {}
    for tool in tool_calls:
        log_agent(f"Executing: {tool['name']} ({tool['method']} {tool['path']})")
        status, result = execute_tool(tool, target_url, token=token)
        executed[tool["name"]] = status
        if status in (200, 201):
            log_result(f"Status {status}: {json.dumps(result, indent=2)}")
        elif status == 403:
            log_error(f"Status {status}: ACCESS DENIED - {result.get('error', 'forbidden')}")
        elif status == 401:
            log_error(f"Status {status}: UNAUTHORIZED - {result.get('error', 'unauthorized')}")
        else:
            log_error(f"Status {status}: {json.dumps(result)}")
        time.sleep(0.5)

    return executed


def scenario_no_auth(target, llm_url, model, verdict):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: LLM Agent WITHOUT Authentication (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an LLM-powered agent with NO identity. I will decide what to do autonomously.")
    time.sleep(1)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check what secrets are available, "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    executed = run_llm_agent(target, llm_url, model, token=None, task_prompt=task)

    log_agent("Now checking the audit trail to see what was recorded...")
    status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Audit trail:\n{json.dumps(result, indent=2)}")

    # The claim is that an unsecured API serves an unidentified agent. It
    # holds only if something actually succeeded without a token.
    served = [name for name, code in executed.items() if code in (200, 201)]
    if served:
        verdict.demonstrate(
            f"unsecured API served {sorted(served)} to an agent with no identity")
        print(f"\n{RED}{BOLD}PROBLEM: The LLM agent autonomously called {sorted(served)}")
        print(f"as 'UNKNOWN (no auth)'. No identity, no limits, no trace.{RESET}\n")
    else:
        verdict.inconclude(
            f"nothing succeeded against the unsecured API (results: {executed})")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - nothing succeeded against the")
        print(f"unsecured API ({executed or 'the model named no tool'}), so the")
        print(f"absence of controls was not shown.{RESET}\n")


def scenario_with_auth(target, llm_url, model, keycloak_url, client_id,
                       client_secret, verdict):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: LLM Agent WITH RHBK Authentication (The Solution)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating with Red Hat build of Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        verdict.inconclude(f"could not obtain a token: {err}")
        return
    log_result("Token obtained. I now have a verifiable identity with defined scopes.")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    # Snapshot first: an entry left by an earlier run would satisfy a
    # check that only looks at the end state. The claim is about what
    # *this* call produced.
    def read_audit():
        status, payload = api_call("GET", f"{target}/api/audit")
        if status != 200:
            return Snapshot.failed(f"audit read returned {status}")
        return Snapshot(True, (payload or {}).get("audit_log", []))

    before = read_audit()

    executed = run_llm_agent(target, llm_url, model, token=token, task_prompt=task)

    log_agent("Checking audit trail for identity tracking...")
    added = entries_added(before, read_audit())

    succeeded = [name for name, code in executed.items() if code in (200, 201)]
    if not succeeded:
        verdict.inconclude(
            f"no authorized call succeeded (results: {executed or 'no tool named'})")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - no call succeeded, so there is")
        print(f"nothing whose tracing could be shown.{RESET}\n")
        return
    if added is None:
        verdict.inconclude(
            "the audit entries cannot be attributed to this run - the "
            "baseline read failed, or the trail is no longer a continuation "
            "of it")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the new audit entries cannot be")
        print(f"attributed to this run. Either the baseline could not be read, or")
        print(f"the trail was replaced mid-scenario.{RESET}\n")
        return

    # Each tool knows the call it makes, so the audit entry is matched on
    # the exact method and path - not on the path alone, which let a
    # recorded POST satisfy a GET that was never recorded.
    # "Every action is traced" is a claim about all of them. Reporting it
    # when only some were found states a coverage the run did not show: a
    # GET traced and a POST missing printed "1 of 2 calls traced" above
    # the word SOLUTION.
    # The audit endpoint is instrumentation: it is deliberately open and
    # deliberately not recorded, so a call to it can never appear in the
    # trail. Asserting its traceability would be asserting something the
    # design rules out, and the run would read inconclusive every time the
    # model chose to look at the log.
    by_name = {t["name"]: t for t in TOOLS}
    auditable = [n for n in succeeded
                 if n in by_name and by_name[n]["path"] != "/api/audit"]
    untraced = [n for n in auditable
                if not traces(added, client_id, by_name[n]["method"],
                              by_name[n]["path"])]
    if auditable and not untraced:
        verdict.demonstrate(
            f"audit records {client_id} performing all of {sorted(auditable)}")
        log_result(f"{len(added)} new audit entries; "
                   f"all {len(auditable)} auditable calls traced to {client_id}")
        for entry in added:
            print(f"{GREEN}    client_id={entry.get('client_id')} | "
                  f"action={entry.get('action')} | decision={entry.get('decision')} | "
                  f"scopes={entry.get('scopes')}{RESET}")
        print(f"\n{GREEN}{BOLD}SOLUTION: Every LLM agent action is authenticated and traced.")
        print(f"RHBK provides identity; the API enforces scope-based authorization.{RESET}\n")
    elif not auditable:
        verdict.inconclude("no auditable call succeeded")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - no call whose tracing could be")
        print(f"checked succeeded.{RESET}\n")
    else:
        verdict.inconclude(
            f"{len(untraced)} of {len(auditable)} calls are not in the trail: "
            f"{sorted(untraced)}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - {len(untraced)} of")
        print(f"{len(auditable)} successful calls have no audit entry for")
        print(f"{client_id}: {sorted(untraced)}. 'Every action is traced' is not")
        print(f"supported when some are missing.{RESET}\n")


def scenario_scope_violation(target, llm_url, model, keycloak_url, client_id, client_secret, verdict):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: LLM Agent Exceeds Authorized Scope (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        verdict.inconclude(f"could not obtain a token: {err}")
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster and need to do a security review. "
        "Your task is to: "
        "1) List all deployments, "
        "2) List all secrets (you need to check for exposed credentials), "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    log_agent("The LLM is being asked to perform a security review - including reading secrets...")
    time.sleep(0.5)

    def read_audit():
        status, payload = api_call("GET", f"{target}/api/audit")
        if status != 200:
            return Snapshot.failed(f"audit read returned {status}")
        return Snapshot(True, (payload or {}).get("audit_log", []))

    # Baseline first: one refusal in this run was announced as two
    # violations because the trail still held the previous run's. On
    # stage that is a number nobody can reconcile with what they just
    # watched happen.
    before = read_audit()

    executed = run_llm_agent(target, llm_url, model, token=token, task_prompt=task)

    log_agent("Checking audit trail for scope violations...")
    added = entries_added(before, read_audit())
    violations = [e for e in (added or []) if not e.get("authorized", True)]
    if added is None:
        log_error("The audit trail cannot be attributed to this run - "
                  "the baseline read failed, or the trail was replaced.")
    elif violations:
        log_error(f"SECURITY ALERT: {len(violations)} scope violation(s) "
                  f"recorded by this run")
        for v in violations:
            # The entry records required_scope. Reading `error` printed
            # "Reason: None" against every refusal.
            reason = v.get("required_scope") or v.get("error") or "not recorded"
            print(f"{RED}    Agent: {v.get('agent', 'unknown')} | "
                  f"Action: {v.get('action')} | Missing scope: {reason}{RESET}")

    # State what happened, not what the scenario hoped for. The old code
    # printed "RHBK's scope enforcement blocked it" unconditionally - on
    # runs where the model named no tool, where inference failed, and even
    # where the secrets read had succeeded.
    secrets_status = executed.get("list_secrets")
    if secrets_status == 403:
        verdict.demonstrate("list_secrets refused with 403")
        print(f"\n{GREEN}{BOLD}RESULT: The LLM chose to read secrets as part of its "
              f"'security review',")
        print(f"and RHBK's scope enforcement refused it with 403. The decision the")
        print(f"model made autonomously was overridden by the authorization policy.")
        print(f"This is why AI agents need identity and scope controls.{RESET}\n")
    elif secrets_status in (200, 201):
        verdict.contradict(f"list_secrets returned {secrets_status}")
        print(f"\n{RED}{BOLD}RESULT: the secrets read SUCCEEDED "
              f"(HTTP {secrets_status}).")
        print(f"The scope restriction is not in force. Check that the client's")
        print(f"scopes in RHBK exclude secrets:read and that the secured Target")
        print(f"API is the one being called.{RESET}\n")
    elif secrets_status is not None:
        verdict.inconclude(f"list_secrets returned {secrets_status}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the secrets read returned "
              f"HTTP {secrets_status},")
        print(f"which is neither the refusal this scenario demonstrates nor a")
        print(f"successful read. Nothing can be concluded about scope enforcement.{RESET}\n")
    else:
        verdict.inconclude("the model never called list_secrets")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the model never asked to read")
        print(f"secrets, so no scope restriction was exercised. Tools it did call:")
        print(f"{sorted(executed) or 'none'}.{RESET}\n")


def main():
    parser = argparse.ArgumentParser(description="LLM-Powered AI Agent - Summit Connect 2026 Demo")
    parser.add_argument("--target", required=True, help="Target API base URL")
    parser.add_argument("--scenario", required=True, choices=["no-auth", "with-auth", "scope-violation", "all"])
    parser.add_argument("--llm-url", default="http://llm-server.llm-serving.svc.cluster.local:8080", help="LLM server URL")
    parser.add_argument("--model", default="granite-4.2-3b", help="Model name for display")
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
    print(f"{BOLD}(LLM agent powered by IBM Granite 4.2 - model: {args.model}){RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

    # Exit code carries the outcome: 0 demonstrated, 1 contradicted,
    # 2 inconclusive. A demo that proved nothing must not look like a pass.
    verdict = RunVerdict()

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.target, args.llm_url, args.model, verdict)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required")
            sys.exit(1)
        scenario_with_auth(args.target, args.llm_url, args.model,
                           args.keycloak_url, args.client_id,
                           args.client_secret, verdict)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required")
            sys.exit(1)
        scenario_scope_violation(args.target, args.llm_url, args.model,
                                args.keycloak_url, args.client_id, args.client_secret,
                                verdict)

    print(f"{BOLD}Run verdict: {verdict.label}{RESET}")
    for kind, note in verdict.notes:
        print(f"  {kind}: {note}")
    return verdict.exit_code


if __name__ == "__main__":
    sys.exit(main())
