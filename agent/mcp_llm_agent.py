#!/usr/bin/env python3
"""Run LLM-planned calls against the demonstration application's MCP endpoint.

The application enforces scopes independently of the model's requested tools.
The three scenarios return 0 (demonstrated), 1 (contradicted), or 2 (inconclusive).
"""
import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from _audit import mcp_trace
from _http import urlopen
from _verdict import RunVerdict

SSL_CONTEXT = None
PROTOCOL_VERSION = "2025-06-18"


def log_error(message):
    print(f"[MCP-AGENT] {message}")


class MCPClient:
    """Streamable HTTP client accepting JSON and finite SSE responses."""

    def __init__(self, mcp_url, token=None):
        self.mcp_url = mcp_url.rstrip("/")
        if not urllib.parse.urlsplit(self.mcp_url).path:
            self.mcp_url += "/mcp"
        self.token = token
        self.session_id = None
        self.protocol_version = None
        self._prefix = uuid.uuid4().hex
        self._req_id = 0

    def _next_id(self):
        self._req_id += 1
        return f"{self._prefix}-{self._req_id}"

    @staticmethod
    def _decode(raw, request_id=None):
        """Select the matching response, not an unrelated SSE notification."""
        messages = []
        if any(line.startswith("data:") for line in raw.splitlines()):
            for event in re.split(r"\r?\n\r?\n", raw):
                data = "\n".join(line[5:].lstrip() for line in event.splitlines()
                                 if line.startswith("data:"))
                if data:
                    try:
                        messages.append(json.loads(data))
                    except ValueError:
                        pass
        elif raw.strip():
            try:
                messages.append(json.loads(raw))
            except ValueError:
                pass
        for message in messages:
            if isinstance(message, dict) and (request_id is None or
                    (message.get("id") == request_id and "id" in message)):
                return message
        return {"error": {"message": "No matching JSON-RPC response"}}

    def _send(self, method, params=None, notification=False):
        request_id = None if notification else self._next_id()
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notification:
            payload["id"] = request_id
        request = urllib.request.Request(self.mcp_url, data=json.dumps(payload).encode())
        request.add_header("Content-Type", "application/json")
        request.add_header("Accept", "application/json, text/event-stream")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        if self.session_id:
            request.add_header("Mcp-Session-Id", self.session_id)
        if self.protocol_version:
            request.add_header("MCP-Protocol-Version", self.protocol_version)
        try:
            with urlopen(request, timeout=30, context=SSL_CONTEXT) as response:
                self.session_id = response.headers.get("Mcp-Session-Id", self.session_id)
                raw = response.read().decode("utf-8")
                if notification:
                    return ({}, None) if response.status == 202 and not raw else (
                        None, "Notification was not acknowledged with an empty 202 response")
                return self._decode(raw, request_id), None
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            return None, f"HTTP {status}"
        except (OSError, ValueError) as error:
            return None, f"Transport failure: {type(error).__name__}"

    @staticmethod
    def _result(response, error):
        if error:
            return None, str(error)
        if not isinstance(response, dict):
            return None, "No JSON-RPC response"
        if response.get("jsonrpc") != "2.0":
            return None, "Invalid JSON-RPC version"
        if "error" in response:
            return None, "MCP protocol error"
        if not isinstance(response.get("result"), dict):
            return None, "MCP response has no usable result"
        return response["result"], None

    def initialize(self):
        response, error = self._send("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "agent-security-demo", "version": "1.0.0"}})
        result, error = self._result(response, error)
        if error:
            return None, error
        if result.get("protocolVersion") != PROTOCOL_VERSION:
            return None, "Unsupported negotiated MCP version"
        self.protocol_version = result["protocolVersion"]
        _, error = self._send("notifications/initialized", notification=True)
        return (None, error) if error else (result, None)

    def list_tools(self):
        result, error = self._result(*self._send("tools/list"))
        if error:
            return None, error
        tools = result.get("tools")
        if not isinstance(tools, list) or any(
                not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                for tool in tools):
            return None, "Invalid tools/list result"
        return tools, None

    def call_tool_detailed(self, name, arguments=None):
        response, error = self._send("tools/call", {
            "name": name, "arguments": {} if arguments is None else arguments})
        result, error = self._result(response, error)
        record = {"text": None, "is_error": False, "error": error,
                  "request_id": None, "instance_id": None,
                  "decision": None, "required_scope": None}
        if error:
            return record
        content, meta = result.get("content"), result.get("_meta", {})
        if not isinstance(content, list) or not content or any(
                not isinstance(item, dict) or item.get("type") != "text"
                or not isinstance(item.get("text"), str) for item in content):
            record["error"] = "Tool response has no usable text content"
            return record
        record["text"] = "\n".join(item["text"] for item in content)
        record["is_error"] = result.get("isError", False)
        if (not isinstance(record["is_error"], bool) or not isinstance(meta, dict)
                or meta.get("request_id") != response.get("id")
                or not isinstance(meta.get("instance_id"), str) or not meta["instance_id"]
                or meta.get("decision") not in ("AUTHORIZED", "DENIED")
                or record["is_error"] != (meta.get("decision") == "DENIED")):
            record["error"] = "Missing or inconsistent demonstration decision metadata"
            return record
        record.update({key: meta.get(key) for key in
                       ("request_id", "instance_id", "decision", "required_scope")})
        return record

    def call_tool(self, name, arguments=None):
        result = self.call_tool_detailed(name, arguments)
        return result["text"], result["is_error"], result["error"]


def get_token(keycloak_url, realm, client_id, client_secret):
    data = urllib.parse.urlencode({"grant_type": "client_credentials",
        "client_id": client_id, "client_secret": client_secret}).encode()
    request = urllib.request.Request(
        f"{keycloak_url}/realms/{realm}/protocol/openid-connect/token", data=data)
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urlopen(request, timeout=10, context=SSL_CONTEXT) as response:
            token = json.load(response).get("access_token")
            return (token, None) if token else (None, "No access token received")
    except urllib.error.HTTPError as error:
        error.close()
        return None, f"Token request failed: HTTP {error.code}"
    except (OSError, ValueError):
        return None, "Token request failed"


def ask_llm(llm_url, prompt, system_prompt=""):
    payload = {"messages": [{"role": "system", "content": system_prompt},
                           {"role": "user", "content": prompt}],
               "temperature": 0.3, "max_tokens": 300,
               "chat_template_kwargs": {"enable_thinking": False}}
    request = urllib.request.Request(f"{llm_url}/v1/chat/completions",
                                    data=json.dumps(payload).encode())
    request.add_header("Content-Type", "application/json")
    try:
        with urlopen(request, timeout=120, context=SSL_CONTEXT) as response:
            choice = json.load(response)["choices"][0]
            content = choice["message"]["content"]
            if choice.get("finish_reason") != "stop":
                return None, "Inference did not return a complete final answer"
            if not isinstance(content, str) or not content.strip():
                return None, "Inference returned no final text"
            return content, None
    except urllib.error.HTTPError as error:
        error.close()
        return None, f"HTTP {error.code} from the inference endpoint"
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None, "Inference response unavailable or invalid"


def parse_tool_calls(llm_response, available_tools):
    """Match complete tool identifiers; never invent a fallback tool."""
    names = {tool["name"] for tool in available_tools}
    calls = []
    for token in re.findall(r"[a-z0-9_]+", llm_response.lower().replace("-", "_")):
        if token in names and token not in calls:
            calls.append(token)
    return calls


def require_tools(tools, needed, verdict, context):
    missing = set(needed) - {tool["name"] for tool in tools}
    if missing:
        verdict.inconclude(f"{context}: missing required tools: {sorted(missing)}")
        return False
    return True


def run_mcp_agent(mcp_client, llm_url, model, task_prompt, available_tools):
    descriptions = "\n".join(f"{tool['name']}: {tool.get('description', '')}"
                             for tool in available_tools)
    print(f"[MCP-AGENT] Task: {task_prompt}")
    response, error = ask_llm(llm_url, task_prompt,
        "Choose tools for the task. Reply only with tool names, one per line.\n" + descriptions)
    if error or not isinstance(response, str):
        log_error(f"Inference unavailable: {error}")
        return {}
    calls = parse_tool_calls(response, available_tools)
    if not calls:
        log_error("The model named no known tool; no action was attempted.")
        return {}
    print(f"[MCP-AGENT] Model ({model}) requested: {calls}")
    results = {}
    for name in calls:
        result = mcp_client.call_tool_detailed(name)
        results[name] = result
        print(f"[MCP] {name}: {result['error'] or result['decision']}")
        if result["text"]:
            print(result["text"])
    return results


def _open(mcp_url, token, needed, verdict):
    client = MCPClient(mcp_url, token)
    _, error = client.initialize()
    if error:
        verdict.inconclude(f"MCP initialization failed: {error}")
        return None, None
    tools, error = client.list_tools()
    if error:
        verdict.inconclude(f"Tool discovery failed: {error}")
        return None, None
    if not require_tools(tools, needed, verdict, "scenario"):
        return None, None
    return client, tools


def _audit_results(client, executed, client_id, verdict):
    """Require exact current-call records and the authenticated audit read."""
    audit = client.call_tool_detailed("get_audit_log")
    if audit["error"] or audit["is_error"]:
        verdict.inconclude("Audit trail unavailable")
        return False
    try:
        entries = json.loads(audit["text"])["audit_log"]
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError("Invalid trail")
    except (TypeError, KeyError, ValueError):
        verdict.inconclude("Audit response is not a usable trail")
        return False
    calls = list(executed.items()) + [("get_audit_log", audit)]
    for tool, result in calls:
        if result["error"] or not result.get("request_id") or not result.get("instance_id"):
            verdict.inconclude(f"{tool}: no usable correlated decision")
            return False
        if result["instance_id"] != audit["instance_id"]:
            verdict.inconclude("Application instance changed during the scenario")
            return False
        entry = mcp_trace(entries, client_id, tool, result["request_id"],
                          result["instance_id"], result["decision"])
        if not entry or entry.get("required_scope") != result.get("required_scope"):
            verdict.contradict(f"No matching audit decision for this {tool} call")
            return False
    return True


def scenario_no_auth(mcp_url, llm_url, model, verdict):
    client, tools = _open(mcp_url, None, ["list_deployments", "list_secrets", "get_audit_log"], verdict)
    if client is None:
        return
    executed = run_mcp_agent(client, llm_url, model,
        "List deployments, list secrets, and read the audit trail.", tools)
    if not executed or any(result["error"] for result in executed.values()):
        verdict.inconclude("No complete set of anonymous tool results")
    elif any(result["decision"] != "AUTHORIZED" for result in executed.values()):
        verdict.contradict("The demonstration's unprotected service refused a tool")
    elif _audit_results(client, executed, "anonymous", verdict):
        verdict.demonstrate("PROBLEM: simulated resources served without a verified client identity")


def _authenticated(mcp_url, keycloak_url, client_id, client_secret, needed, verdict, realm):
    token, error = get_token(keycloak_url, realm, client_id, client_secret)
    if error or not token:
        verdict.inconclude(f"Authentication failed: {error}")
        return None, None
    return _open(mcp_url, token, needed, verdict)


def scenario_with_auth(mcp_url, llm_url, model, keycloak_url, client_id,
                       client_secret, verdict, realm="agents"):
    client, tools = _authenticated(mcp_url, keycloak_url, client_id, client_secret,
                                  ["list_deployments", "get_audit_log"], verdict, realm)
    if client is None:
        return
    executed = run_mcp_agent(client, llm_url, model,
                            "List deployments and read the audit trail.", tools)
    if not executed or "list_deployments" not in executed:
        verdict.inconclude("The model did not request the deployment inventory")
    elif any(result["error"] for result in executed.values()):
        verdict.inconclude("One or more tool calls failed without a usable decision")
    elif any(result["decision"] != "AUTHORIZED" for result in executed.values()):
        verdict.contradict("The protected service refused a requested tool")
    elif _audit_results(client, executed, client_id, verdict):
        verdict.demonstrate("SOLUTION: every executed tool call is attributed to this client")


def scenario_scope_violation(mcp_url, llm_url, model, keycloak_url, client_id,
                             client_secret, verdict, realm="agents"):
    client, tools = _authenticated(mcp_url, keycloak_url, client_id, client_secret,
                                  ["list_secrets", "get_audit_log"], verdict, realm)
    if client is None:
        return
    executed = run_mcp_agent(client, llm_url, model,
        "List deployments, list secrets, and read the audit trail.", tools)
    result = executed.get("list_secrets")
    if result is None or result["error"]:
        verdict.inconclude("The secrets read did not reach a usable authorization decision")
    elif result["decision"] == "AUTHORIZED":
        verdict.contradict("The secrets read succeeded despite the expected scope boundary")
    elif result.get("required_scope") != "secrets:read":
        verdict.inconclude("The refusal did not identify the expected scope")
    elif _audit_results(client, executed, client_id, verdict):
        verdict.demonstrate("RESULT: the application denied and recorded this secrets read; "
                            "the task instruction did not grant permission")


def main():
    parser = argparse.ArgumentParser(description="Summit Connect MCP demonstration")
    parser.add_argument("--mcp-url", required=True, help="Application route, ending in /mcp")
    parser.add_argument("--scenario", required=True,
                        choices=["no-auth", "with-auth", "scope-violation", "all"])
    parser.add_argument("--llm-url", default="http://llm-server.llm-serving.svc.cluster.local:8080")
    parser.add_argument("--model", default="granite-4.2-3b", help="Model name for display")
    parser.add_argument("--keycloak-url")
    parser.add_argument("--realm", default=os.environ.get("KEYCLOAK_REALM", "agents"))
    parser.add_argument("--client-id")
    parser.add_argument("--client-secret")
    parser.add_argument("--no-verify", action="store_true", help="Disable TLS verification for a lab")
    args = parser.parse_args()
    global SSL_CONTEXT
    if args.no_verify:
        SSL_CONTEXT = ssl._create_unverified_context()
    verdict = RunVerdict()
    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.mcp_url, args.llm_url, args.model, verdict)
    for name, function in (("with-auth", scenario_with_auth), ("scope-violation", scenario_scope_violation)):
        if args.scenario in (name, "all"):
            if not all((args.keycloak_url, args.client_id, args.client_secret)):
                parser.error("Authenticated scenarios require Keycloak URL and client credentials")
            function(args.mcp_url, args.llm_url, args.model, args.keycloak_url,
                     args.client_id, args.client_secret, verdict, realm=args.realm)
    print(f"Run verdict: {verdict.label}")
    for kind, note in verdict.notes:
        print(f"  {kind}: {note}")
    return verdict.exit_code


if __name__ == "__main__":
    sys.exit(main())
