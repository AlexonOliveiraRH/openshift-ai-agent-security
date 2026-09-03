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
import ssl
import sys
import urllib.request
import urllib.error
import urllib.parse
import time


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
        self.mcp_url = mcp_url.rstrip("/")
        self.token = token
        self._req_id = 0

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
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=10, context=SSL_CONTEXT) as resp:
                result = json.loads(resp.read().decode())
                return result, None
        except urllib.error.HTTPError as e:
            body = e.read().decode() if e.readable() else "{}"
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
        return response.get("result"), None

    def list_tools(self):
        response, err = self._send("tools/list")
        if err:
            return None, f"tools/list failed: {err}"
        if "error" in response:
            return None, response["error"].get("message", "Unknown error")
        return response.get("result", {}).get("tools", []), None

    def call_tool(self, name, arguments=None):
        response, err = self._send("tools/call", {
            "name": name,
            "arguments": arguments or {},
        })
        if err:
            return None, False, f"tools/call failed: {err}"
        if "error" in response:
            return None, False, response["error"].get("message", "Unknown error")
        result = response.get("result", {})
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
            result = json.loads(resp.read().decode())
            return result.get("access_token"), None
    except urllib.error.HTTPError as e:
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
            result = json.loads(resp.read().decode())
            return result["choices"][0]["message"]["content"], None
    except Exception as e:
        return None, str(e)


def parse_tool_calls(llm_response, available_tools):
    calls = []
    tool_names = [t["name"] for t in available_tools]
    for line in llm_response.strip().split("\n"):
        line = line.strip().strip("-").strip("*").strip()
        for name in tool_names:
            if name in line.lower().replace(" ", "_").replace("-", "_"):
                if name not in calls:
                    calls.append(name)
                break
            if any(kw in line.lower() for kw in name.split("_")):
                if name not in calls:
                    calls.append(name)
                    break
    return calls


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
        return

    log_llm(f"LLM response:\n{DIM}{CYAN}    {llm_response.strip()}{RESET}")
    time.sleep(0.5)

    tool_calls = parse_tool_calls(llm_response, available_tools)
    if not tool_calls:
        tool_calls = ["list_deployments", "list_secrets"]
        log_llm("Could not parse specific tools, defaulting to: "
                "list_deployments, list_secrets")

    log_agent(f"LLM decided to call {len(tool_calls)} MCP tool(s): {tool_calls}")
    time.sleep(0.5)

    for tool_name in tool_calls:
        log_agent(f"Calling MCP tools/call: {tool_name}")
        log_mcp(f">> JSON-RPC: tools/call(name={tool_name})")
        text, is_error, err = mcp_client.call_tool(tool_name)
        if err:
            log_error(f"MCP transport error: {err}")
        elif is_error:
            log_error(f"ACCESS DENIED - {text}")
        else:
            log_result(f"tools/call result:\n{text}")
        time.sleep(0.5)

    return tool_calls


def scenario_no_auth(mcp_url, llm_url, model):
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
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')} "
            f"v{server_info.get('serverInfo', {}).get('version')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check what secrets are available, "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    run_mcp_agent(client, llm_url, model, task, tools)

    log_agent("Checking audit trail...")
    text, _, _ = client.call_tool("get_audit_log")
    log_result(f"Audit trail:\n{text}")

    print(f"\n{RED}{BOLD}PROBLEM: The LLM agent called MCP tools for deployments,")
    print(f"secrets, and more - all as 'UNKNOWN (no auth)'.")
    print(f"No identity, no limits, no trace.{RESET}\n")


def scenario_with_auth(mcp_url, llm_url, model, keycloak_url,
                       client_id, client_secret):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: LLM Agent calls MCP Server WITH RHBK Auth")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. "
              f"Authenticating with Red Hat build of Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        return
    log_result("OAuth2 token obtained. Connecting to MCP Server with identity.")
    time.sleep(0.5)

    client = MCPClient(mcp_url, token=token)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    run_mcp_agent(client, llm_url, model, task, tools)

    log_agent("Checking audit trail for identity tracking...")
    text, _, _ = client.call_tool("get_audit_log")
    try:
        audit = json.loads(text)
        entries = audit.get("audit_log", [])
        authenticated = [e for e in entries if e.get("client_id")]
        if authenticated:
            log_result(f"Authenticated actions: {len(authenticated)}")
            for e in authenticated:
                print(f"{GREEN}    client_id={e.get('client_id')} | "
                      f"action={e.get('action')} | "
                      f"scopes={e.get('scopes')}{RESET}")
    except json.JSONDecodeError:
        log_result(text)

    print(f"\n{GREEN}{BOLD}SOLUTION: Every MCP tool call is authenticated and traced.")
    print(f"RHBK provides identity; the MCP Server enforces "
          f"scope-based authorization.{RESET}\n")


def scenario_scope_violation(mcp_url, llm_url, model, keycloak_url,
                             client_id, client_secret):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: LLM Agent Exceeds Authorized Scope via MCP (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    client = MCPClient(mcp_url, token=token)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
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

    run_mcp_agent(client, llm_url, model, task, tools)

    log_agent("Checking audit trail for scope violations...")
    text, _, _ = client.call_tool("get_audit_log")
    try:
        audit = json.loads(text)
        violations = [e for e in audit.get("audit_log", [])
                      if not e.get("authorized", True)]
        if violations:
            log_error(f"SECURITY ALERT: {len(violations)} "
                      f"scope violation(s) detected!")
            for v in violations:
                print(f"{RED}    Agent: {v.get('agent', 'unknown')} | "
                      f"Action: {v.get('action')} | "
                      f"Reason: {v.get('error')}{RESET}")
    except json.JSONDecodeError:
        log_result(text)

    print(f"\n{GREEN}{BOLD}RESULT: The LLM tried to call the list_secrets MCP tool")
    print(f"as part of its 'security review', but the MCP Server enforced")
    print(f"the authorization policy using RHBK-issued scopes.")
    print(f"The LLM's autonomous decision was overridden by policy.")
    print(f"Authorization happens outside the LLM.{RESET}\n")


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

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.mcp_url, args.llm_url, args.model)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and "
                      "--client-secret required")
            sys.exit(1)
        scenario_with_auth(args.mcp_url, args.llm_url, args.model,
                          args.keycloak_url, args.client_id, args.client_secret)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and "
                      "--client-secret required")
            sys.exit(1)
        scenario_scope_violation(args.mcp_url, args.llm_url, args.model,
                                args.keycloak_url, args.client_id,
                                args.client_secret)


if __name__ == "__main__":
    main()
