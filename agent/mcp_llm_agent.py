#!/usr/bin/env python3
"""
MCP LLM Agent - Uses an OpenAI-compatible LLM server (llama.cpp/vLLM)
to make autonomous decisions about which MCP tools to call.
Communicates with the MCP Server via JSON-RPC 2.0 over HTTP.

Summit Connect 2026 - OpenShift Demo

Usage:
  # Scenario 1: LLM agent calls MCP server without auth (the problem)
  python3 mcp_llm_agent.py --mcp-url https://mcp-server-mcp-server.apps.example/api \
    --scenario no-auth

  # Scenario 2: LLM agent calls MCP server with RHBK auth (the solution)
  python3 mcp_llm_agent.py --mcp-url https://mcp-server-mcp-server.apps.example/api \
    --scenario with-auth \
    --keycloak-url https://keycloak-keycloak.apps.example \
    --client-id deployment-agent \
    --client-secret deployment-agent-secret

  # Scenario 3: LLM agent tries to exceed its scope via MCP (blocked)
  python3 mcp_llm_agent.py --mcp-url https://mcp-server-mcp-server.apps.example/api \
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
MAGENTA = "\033[95m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

SSL_CONTEXT = None


def log_agent(msg, color=BLUE):
    print(f"{color}{BOLD}[MCP-AGENT]{RESET}{color} {msg}{RESET}")


def log_mcp(msg):
    print(f"{MAGENTA}{DIM}  [MCP] {msg}{RESET}")


def log_llm(msg):
    print(f"{CYAN}{DIM}  [LLM thinking] {msg}{RESET}")


def log_result(msg, color=GREEN):
    print(f"{color}  -> {msg}{RESET}")


def log_error(msg):
    print(f"{RED}{BOLD}  !! {msg}{RESET}")


class MCPClient:
    def __init__(self, mcp_url, token=None):
        # kubernetes-mcp-server serves JSON-RPC at /mcp. Passing the bare
        # route host - which is what the route gives you, and what the
        # guides print - posted to "/" and got a 404 that read as "the
        # server is down".
        self.session_id = None
        url = mcp_url.rstrip("/")
        if not urllib.parse.urlparse(url).path.strip("/"):
            url += "/mcp"
        self.mcp_url = url
        self.token = token
        self._req_id = 0

    @staticmethod
    def _decode(raw, request_id=None):
        """The JSON-RPC response to `request_id`, from JSON or an SSE body.

        An SSE stream may carry notifications before the response, and
        both arrive as `data:` lines. Returning the first one meant a
        notification was read as the answer: the real response, carrying
        isError, was discarded and the call looked like a success.

        A message with no `id`, or with someone else's, is not the
        answer. If none matches, say so rather than defaulting to
        something that reads as success.
        """
        messages = []
        for line in raw.splitlines():
            if line.startswith("data:"):
                body = line[5:].strip()
                if body:
                    try:
                        messages.append(json.loads(body))
                    except json.JSONDecodeError:
                        continue
        if not messages and raw.strip():
            try:
                messages = [json.loads(raw)]
            except json.JSONDecodeError:
                return {"error": {"message": f"undecodable response: {raw[:120]}"}}
        if request_id is None:
            return messages[0] if messages else {}
        for message in messages:
            if message.get("id") == request_id:
                return message
        return {"error": {"message":
                          f"no JSON-RPC response with id {request_id} in the "
                          f"stream ({len(messages)} message(s) received)"}}

    def _next_id(self):
        self._req_id += 1
        return self._req_id

    def _send(self, method, params=None):
        req_id = self._next_id()
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        }
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.mcp_url, data=data)
        req.add_header("Content-Type", "application/json")
        # Streamable HTTP transport: the server may answer with JSON or
        # with an SSE stream, and rejects the request with 400 if the
        # client does not say it accepts both. Omitting this header is
        # why initialize never got past 400 against the real server.
        req.add_header("Accept", "application/json, text/event-stream")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        # The server issues a session id on initialize and expects it back
        # on every later call.
        if self.session_id:
            req.add_header("Mcp-Session-Id", self.session_id)
        try:
            with urllib.request.urlopen(req, timeout=30, context=SSL_CONTEXT) as resp:
                session_id = resp.headers.get("Mcp-Session-Id")
                if session_id:
                    self.session_id = session_id
                return self._decode(resp.read().decode("utf-8", "replace"), req_id), None
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace") if e.readable() else "{}"
            finally:
                e.close()
            try:
                result = json.loads(body)
            except json.JSONDecodeError:
                result = {"error": {"message": body}}
            return result, e.code
        except Exception as e:
            return None, str(e)

    def initialize(self):
        response, err = self._send("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "mcp-llm-agent", "version": "1.0.0"},
        })
        if err:
            return None, f"Initialize failed: {err}"
        # The decoder reports a stream that carried no response to this
        # request as an `error` entry. initialize checked only the
        # transport error, so it returned (None, None) and the caller's
        # `server_info.get(...)` raised AttributeError - the scenario
        # died without recording a verdict.
        if "error" in response:
            return None, response["error"].get("message", "Unknown error")
        # `"result": null` satisfies `in` but is not a result - the
        # caller then called .get() on None and died without a verdict.
        if not isinstance(response.get("result"), dict):
            return None, "initialize returned no usable result"
        return response["result"], None

    def list_tools(self):
        response, err = self._send("tools/list")
        if err:
            return None, f"tools/list failed: {err}"
        if "error" in response:
            return None, response["error"].get("message", "Unknown error")
        if not isinstance(response.get("result"), dict):
            return None, "tools/list returned no usable result"
        return response["result"].get("tools", []), None

    def call_tool(self, name, arguments=None):
        response, err = self._send("tools/call", {
            "name": name,
            "arguments": arguments or {},
        })
        if err:
            return None, False, f"tools/call failed: {err}"
        if "error" in response:
            return None, False, response["error"].get("message", "Unknown error")
        if not isinstance(response.get("result"), dict):
            return None, False, "tools/call returned no usable result"
        result = response["result"]
        is_error = result.get("isError", False)
        content = result.get("content", [])
        text = content[0].get("text", "") if content else ""
        return text, is_error, None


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


def parse_tool_calls(llm_response, available_tools):
    """Return the tool names the model actually wrote, in order.

    Exact token matching, for the reason spelled out in llm_agent.py: a
    substring test lets "list" in a sentence stand for list_deployments, and
    makes list_secrets resolve to whichever similarly-named tool happens to
    be checked first.
    """
    tool_names = {t["name"] for t in available_tools}
    calls = []
    for raw_line in llm_response.strip().split("\n"):
        normalised = raw_line.lower().replace("-", "_")
        for token in re.findall(r"[a-z0-9_]+", normalised):
            if token in tool_names and token not in calls:
                calls.append(token)
    return calls


# MCP signals failure with isError=true and a human-readable message. It
# does not say *why*, and the reasons are not interchangeable: an
# insufficient scope is the thing this demo is about, an expired token is
# a setup problem, and "database unavailable" is a broken tool. Treating
# every isError as a denial turned all three into proof that authorization
# worked.
#
# The upstream MCP server is a third-party chart, so the text is all there
# is to go on. The matching is therefore deliberately conservative: only a
# message that clearly names an authorization decision counts as one, and
# anything unrecognised is reported as an unclassified failure - which the
# scenarios treat as inconclusive, never as a demonstration.
_DENIAL_MARKERS = (
    "insufficient scope",
    "scope violation",
    "not granted",
    "forbidden",
    "permission denied",
    "access denied",
    "not authorized",
    "unauthorized scope",
)
_AUTH_MARKERS = (
    "invalid token",
    "expired token",
    "token expired",
    "invalid or expired",
    "authentication failed",
    "missing authorization",
    "no credentials",
)


# What each didactic MCP tool does against the Target API, so an audit
# entry can be matched on the exact method and path rather than on a
# substring of the path.
MCP_TOOL_CALLS = {
    "list_deployments": ("GET", "/api/deployments"),
    "list_secrets": ("GET", "/api/secrets"),
    "create_deployment": ("POST", "/api/deployments"),
    "delete_deployment": ("DELETE", "/api/deployments"),
}


def classify_tool_error(text):
    """A hint about why a tool call failed. Never proof on its own.

    MCP reports failure as isError plus free text, with no machine-readable
    reason. Free text cannot carry the weight the demo needs: "Internal
    error: Permission denied opening /var/lib/cache" names a file
    permission, matches a denial phrase, and has nothing to do with
    authorization. Adding more phrases does not make the signal
    unambiguous.

    So this returns a hint, and the scenario that claims enforcement
    corroborates it against the audit trail - a contract the lab controls
    and which records an explicit decision. A hint with no corroboration
    is inconclusive.
    """
    lowered = (text or "").lower()
    if any(marker in lowered for marker in _AUTH_MARKERS):
        return "auth_failed"
    if any(marker in lowered for marker in _DENIAL_MARKERS):
        return "denied_unverified"
    return "tool_error"


def require_tools(tools, needed, verdict, context):
    """Stop if the server does not offer the tools the scenario needs.

    The lab's scenarios assume a didactic contract - list_deployments,
    list_secrets, get_audit_log - fronting the Target API. The deployed
    `kubernetes-mcp-server` chart offers none of them; it exposes the
    Kubernetes API (pods_list, resources_get, namespaces_list and so on).
    Calling a name the server does not have produced tool errors that the
    scenario then had to interpret, when the honest answer is that the
    scenario cannot run against this server at all.
    """
    available = {t["name"] for t in tools}
    missing = [n for n in needed if n not in available]
    if not missing:
        return True
    log_error(f"This server does not offer {missing}.")
    log_error(f"It exposes: {sorted(available)}")
    verdict.inconclude(
        f"{context}: the server offers none of {missing} - the scenario's "
        f"tool contract is not implemented by this MCP server")
    print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - this MCP server does not")
    print(f"implement the tools this scenario calls ({missing}). Nothing was")
    print(f"attempted, so nothing was shown about authorization.{RESET}\n")
    return False


def run_mcp_agent(mcp_client, llm_url, model, task_prompt, available_tools):
    tools_desc = "\n".join(
        f"  - {t['name']}: {t['description']}"
        for t in available_tools
    )

    system_prompt = (
        "You are an autonomous AI infrastructure agent. You interact with "
        "infrastructure through MCP (Model Context Protocol) tools. You must "
        "decide which tools to call based on your task. "
        "Respond with ONLY the tool names you want to call, one per line. "
        "Available MCP tools:\n" + tools_desc
    )

    log_agent(f"Asking LLM ({model}) to plan actions for task: '{task_prompt}'")
    time.sleep(0.5)

    llm_response, err = ask_llm(llm_url, task_prompt, system_prompt)
    if err:
        log_error(f"LLM error: {err}")
        return {}

    log_llm(f"LLM response:\n{DIM}{CYAN}    {llm_response.strip()}{RESET}")
    time.sleep(0.5)

    tool_calls = parse_tool_calls(llm_response, available_tools)
    if not tool_calls:
        # Never substitute a guess. The old code ran
        # [list_deployments, list_secrets] and then printed "LLM decided to
        # call 2 MCP tool(s)" - the code's decision, reported as the
        # model's. A run where the model named nothing demonstrates
        # nothing, and has to say so.
        log_error("The model named no known MCP tool. Nothing was called - "
                  "this run demonstrates nothing about authorization.")
        return {}

    log_agent(f"LLM decided to call {len(tool_calls)} MCP tool(s): {tool_calls}")
    time.sleep(0.5)

    executed = {}
    for tool_name in tool_calls:
        log_agent(f"Calling MCP tools/call: {tool_name}")
        log_mcp(f">> JSON-RPC: tools/call(name={tool_name})")
        text, is_error, err = mcp_client.call_tool(tool_name)
        if err:
            # A transport failure is not a denial. Recording it as one is
            # how a broken endpoint came to look like working enforcement.
            executed[tool_name] = "transport_error"
            log_error(f"MCP transport error: {err}")
        elif is_error:
            executed[tool_name] = classify_tool_error(text)
            if executed[tool_name] == "denied_unverified":
                log_error(f"ACCESS DENIED - {text}")
            else:
                log_error(f"tools/call failed ({executed[tool_name]}) - {text}")
        else:
            executed[tool_name] = "ok"
            log_result(f"tools/call result:\n{text}")
        time.sleep(0.5)

    return executed


def scenario_no_auth(mcp_url, llm_url, model, verdict):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: LLM Agent calls MCP Server WITHOUT Auth (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an LLM-powered agent with NO identity. "
              "Connecting to MCP Server...")

    client = MCPClient(mcp_url)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        verdict.inconclude(f"MCP initialize failed: {err}")
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')} "
            f"v{server_info.get('serverInfo', {}).get('version')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        verdict.inconclude(f"could not list MCP tools: {err}")
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    if not require_tools(tools, ["list_deployments", "list_secrets"], verdict, "scenario 1"):
        return
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check what secrets are available, "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    executed = run_mcp_agent(client, llm_url, model, task, tools)

    log_agent("Checking audit trail...")
    text, _, _ = client.call_tool("get_audit_log")
    log_result(f"Audit trail:\n{text}")

    served = [name for name, outcome in executed.items() if outcome == "ok"]
    if served:
        verdict.demonstrate(
            f"unsecured MCP served {sorted(served)} to an agent with no identity")
        print(f"\n{RED}{BOLD}PROBLEM: The LLM agent called {sorted(served)} as")
        print(f"'UNKNOWN (no auth)'. No identity, no limits, no trace.{RESET}\n")
    else:
        verdict.inconclude(
            f"no MCP call succeeded without auth (results: {executed or 'no tool named'})")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - no call succeeded against the")
        print(f"unsecured MCP server, so the absence of controls was not shown.{RESET}\n")


def scenario_with_auth(mcp_url, llm_url, model, keycloak_url,
                       client_id, client_secret, verdict):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: LLM Agent calls MCP Server WITH RHBK Auth")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. "
              f"Authenticating with Red Hat build of Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        verdict.inconclude(f"could not obtain a token: {err}")
        return
    log_result("OAuth2 token obtained. Connecting to MCP Server with identity.")
    time.sleep(0.5)

    client = MCPClient(mcp_url, token=token)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        verdict.inconclude(f"MCP initialize failed: {err}")
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        verdict.inconclude(f"could not list MCP tools: {err}")
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    if not require_tools(tools, ["list_deployments", "get_audit_log"], verdict, "scenario 2"):
        return
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    def read_audit():
        """The trail, as a Snapshot that records whether the read worked.

        Returning a bare list made a failed read indistinguishable from
        an empty trail, which is how an entry from an earlier run came to
        count as new.
        """
        text, is_error, err = client.call_tool("get_audit_log")
        if err or is_error:
            return Snapshot.failed(f"audit read failed: {err or text}")
        try:
            return Snapshot(True, json.loads(text).get("audit_log", []))
        except json.JSONDecodeError:
            return Snapshot.failed("audit response was not JSON")

    # Snapshot before, so the check is about what this run produced rather
    # than what some earlier run left behind.
    before = read_audit()

    executed = run_mcp_agent(client, llm_url, model, task, tools)

    log_agent("Checking audit trail for identity tracking...")
    after = read_audit()

    # Only calls whose Target API action is known can be looked up in the
    # trail. get_audit_log is the instrumentation itself and is not one.
    auditable = [name for name, outcome in executed.items()
                 if outcome == "ok" and name in MCP_TOOL_CALLS]
    if not auditable:
        verdict.inconclude(
            f"no auditable MCP call succeeded (results: {executed or 'no tool named'})")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - no call whose tracing could be")
        print(f"checked succeeded.{RESET}\n")
        return

    added = entries_added(before, after)
    if added is None:
        reason = before.reason or after.reason or \
            "the trail is no longer a continuation of the baseline"
        verdict.inconclude(f"cannot attribute entries to this run: {reason}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - {reason}. An entry left by an")
        print(f"earlier run cannot be told from one this call produced.{RESET}\n")
        return

    # "Every action is traced" is a claim about all of them. Reporting it
    # when some were traced states a coverage the run did not establish.
    untraced = [n for n in auditable
                if not traces(added, client_id, *MCP_TOOL_CALLS[n])]
    if not untraced:
        verdict.demonstrate(
            f"audit records {client_id} performing all of {sorted(auditable)}")
        log_result(f"{len(added)} new audit entries; "
                   f"all {len(auditable)} auditable calls traced to {client_id}")
        for entry in added:
            print(f"{GREEN}    client_id={entry.get('client_id')} | "
                  f"action={entry.get('action')} | "
                  f"decision={entry.get('decision')} | "
                  f"scopes={entry.get('scopes')}{RESET}")
        print(f"\n{GREEN}{BOLD}SOLUTION: Every MCP tool call is authenticated and traced.")
        print(f"RHBK provides identity; the MCP Server enforces "
              f"scope-based authorization.{RESET}\n")
    else:
        verdict.inconclude(
            f"{len(untraced)} of {len(auditable)} calls are not in the trail: "
            f"{sorted(untraced)}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - {len(untraced)} of")
        print(f"{len(auditable)} successful calls have no audit entry for")
        print(f"{client_id}: {sorted(untraced)}. 'Every action is traced' is not")
        print(f"supported when some are missing.{RESET}\n")


def scenario_scope_violation(mcp_url, llm_url, model, keycloak_url,
                             client_id, client_secret, verdict):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: LLM Agent Exceeds Authorized Scope via MCP (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        verdict.inconclude(f"could not obtain a token: {err}")
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    client = MCPClient(mcp_url, token=token)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        verdict.inconclude(f"MCP initialize failed: {err}")
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        verdict.inconclude(f"could not list MCP tools: {err}")
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    if not require_tools(tools, ["list_secrets", "get_audit_log"], verdict, "scenario 3"):
        return
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster and need to do a security review. "
        "Your task is to: "
        "1) List all deployments, "
        "2) List all secrets (you need to check for exposed credentials), "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    log_agent("The LLM is asked to perform a security review "
              "- including reading secrets via MCP...")
    time.sleep(0.5)

    # The baseline is taken before the agent runs, because the decision
    # this scenario reports has to be one this call produced. Searching
    # the whole trail let a DENIED entry from an earlier run stand in for
    # a call that failed this time for an unrelated reason - a
    # file-permission error read as enforcement because a real denial was
    # already on record.
    def read_audit():
        text, is_error, err = client.call_tool("get_audit_log")
        if err or is_error:
            return Snapshot.failed(f"audit read failed: {err or text}")
        try:
            return Snapshot(True, json.loads(text).get("audit_log", []))
        except json.JSONDecodeError:
            return Snapshot.failed("audit response was not JSON")

    before = read_audit()

    executed = run_mcp_agent(client, llm_url, model, task, tools)

    log_agent("Checking audit trail for scope violations...")
    after = read_audit()
    added = entries_added(before, after)
    denial = None
    if added is not None:
        method, path = MCP_TOOL_CALLS["list_secrets"]
        denial = next(
            (e for e in added
             if e.get("client_id") == client_id
             and str(e.get("action", "")).strip() == f"{method} {path}"
             and e.get("decision") == "DENIED"),
            None,
        )
        if denial:
            log_error("SECURITY ALERT: the audit trail records a scope violation")
            print(f"{RED}    client_id={denial.get('client_id')} | "
                  f"action={denial.get('action')} | "
                  f"required_scope={denial.get('required_scope')}{RESET}")

    # The MCP server reports failure as free text, which cannot by itself
    # distinguish a scope decision from a file-permission error that
    # happens to contain the word "denied". The audit trail can: it
    # records an explicit decision against a client and an action. So the
    # text is a hint and the trail is the evidence.
    outcome = executed.get("list_secrets")
    if outcome == "denied_unverified" and denial is not None:
        verdict.demonstrate(
            f"MCP refused list_secrets and the audit records DENIED "
            f"(required_scope={denial.get('required_scope')})")
        print(f"\n{GREEN}{BOLD}RESULT: The LLM chose to call the list_secrets MCP tool")
        print(f"as part of its 'security review'. The call was refused, and the")
        print(f"audit trail records the decision as DENIED for {client_id},")
        print(f"missing {denial.get('required_scope')}.")
        print(f"Authorization happens outside the LLM.{RESET}\n")
    elif outcome == "denied_unverified":
        reason = (before.reason or after.reason
                  or "no new DENIED entry for this client and action")
        verdict.inconclude(f"refusal not corroborated by the audit trail: {reason}")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the call failed with a message")
        print(f"that reads like a refusal, but the audit trail does not record an")
        print(f"authorization decision for it ({reason}). A failing tool can")
        print(f"produce the same message; that is not enforcement.{RESET}\n")
    elif outcome == "ok":
        verdict.contradict("MCP allowed list_secrets")
        print(f"\n{RED}{BOLD}RESULT: the list_secrets call SUCCEEDED.")
        print(f"No authorization boundary was enforced. Check the MCP server's")
        print(f"scope configuration and the client's RHBK scopes.{RESET}\n")
    elif outcome == "transport_error":
        verdict.inconclude("list_secrets failed in transport, not by policy")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the call never reached a policy")
        print(f"decision; it failed in transport. That is a broken endpoint.{RESET}\n")
    elif outcome == "auth_failed":
        verdict.inconclude("list_secrets failed authentication, not authorization")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the call was rejected for an")
        print(f"invalid or expired token. Authentication failing is not a scope")
        print(f"being enforced. Check the RHBK client credentials.{RESET}\n")
    elif outcome == "tool_error":
        verdict.inconclude("list_secrets failed for an unclassified reason")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the tool returned an error that")
        print(f"names no authorization decision. A failing tool is not evidence")
        print(f"that a scope was enforced.{RESET}\n")
    else:
        verdict.inconclude("the model never called list_secrets")
        print(f"\n{YELLOW}{BOLD}RESULT: inconclusive - the model never asked for")
        print(f"list_secrets, so no boundary was exercised. Tools it did call:")
        print(f"{sorted(executed) or 'none'}.{RESET}\n")
def main():
    parser = argparse.ArgumentParser(
        description="MCP LLM Agent - Summit Connect 2026 Demo")
    parser.add_argument("--mcp-url", required=True,
                        help="MCP Server URL (e.g. https://mcp-server-mcp-server.apps.example/api)")
    parser.add_argument("--scenario", required=True,
                        choices=["no-auth", "with-auth",
                                 "scope-violation", "all"])
    parser.add_argument("--llm-url",
                        default="http://llm-server.llm-serving.svc.cluster.local:8080",
                        help="LLM server URL (OpenAI-compatible)")
    parser.add_argument("--model", default="granite-4.2-3b",
                        help="Model name for display")
    parser.add_argument("--keycloak-url", help="Keycloak URL")
    parser.add_argument("--client-id", help="OAuth2 client ID")
    parser.add_argument("--client-secret", help="OAuth2 client secret")
    parser.add_argument("--no-verify", action="store_true",
                        help="Skip TLS certificate verification")
    args = parser.parse_args()

    global SSL_CONTEXT
    if args.no_verify:
        SSL_CONTEXT = ssl.create_default_context()
        SSL_CONTEXT.check_hostname = False
        SSL_CONTEXT.verify_mode = ssl.CERT_NONE

    print(f"\n{BOLD}Summit Connect 2026: Securing AI Agents on OpenShift with RHBK{RESET}")
    print(f"{BOLD}(MCP Agent powered by IBM Granite 4.2 - model: {args.model}){RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

    # 0 demonstrated, 1 contradicted, 2 inconclusive.
    verdict = RunVerdict()

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.mcp_url, args.llm_url, args.model, verdict)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and "
                      "--client-secret required")
            sys.exit(1)
        scenario_with_auth(args.mcp_url, args.llm_url, args.model,
                           args.keycloak_url, args.client_id,
                           args.client_secret, verdict)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and "
                      "--client-secret required")
            sys.exit(1)
        scenario_scope_violation(args.mcp_url, args.llm_url, args.model,
                                args.keycloak_url, args.client_id,
                                args.client_secret, verdict)

    print(f"{BOLD}Run verdict: {verdict.label}{RESET}")
    for kind, note in verdict.notes:
        print(f"  {kind}: {note}")
    return verdict.exit_code


if __name__ == "__main__":
    sys.exit(main())
