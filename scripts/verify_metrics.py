#!/usr/bin/env python3
"""Check counter growth for REST, MCP, or both transports.

Every expected series needs a baseline and a stable application instance.
Run one measurement at a time without other traffic using the same client.
The counters are aggregate measurements, not per-request audit records.

    python3 scripts/verify_metrics.py --transport all

The default transport is REST. --compare is diagnostic, not acceptance.
"""

import argparse
import json
import math
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent"))
from _http import urlopen

NAMESPACE = os.environ.get("AGENT_NAMESPACE", "agent-demo")
SERVICE = "target-api"

CLIENT = os.environ.get("CLIENT_ID", "deployment-agent")

EXPECTED = [
    ("agent_auth_requests_total", "authorized", "GET /api/deployments"),
    ("agent_auth_requests_total", "denied", "GET /api/secrets"),
    ("agent_scope_violations_total", None, "GET /api/secrets"),
]
EXPECTED_BY_TRANSPORT = {"rest": EXPECTED, "mcp": [
    ("agent_auth_requests_total", "authorized", "MCP list_deployments"),
    ("agent_auth_requests_total", "denied", "MCP list_secrets"),
    ("agent_scope_violations_total", None, "MCP list_secrets"),
]}

SSL_CONTEXT = ssl.create_default_context()
SSL_CONTEXT.check_hostname = False
SSL_CONTEXT.verify_mode = ssl.CERT_NONE


def oc(*args):
    result = subprocess.run(["oc", *args], capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"ERROR: oc {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def query(thanos, token, promql):
    """Run a PromQL query, or exit. An unreachable Thanos is not zero."""
    url = f"{thanos}/api/v1/query?" + urllib.parse.urlencode({"query": promql})
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urlopen(request, timeout=30, context=SSL_CONTEXT) as response:
            payload = json.load(response)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        sys.exit(f"ERROR: cannot query Thanos: {exc}")
    if payload.get("status") != "success":
        sys.exit(f"ERROR: Thanos rejected the query: {payload}")
    return payload["data"]["result"]


def snapshot(thanos, token, transports=("rest",)):
    """Per-series counts, keyed by the labels that make a series itself.

    service_instance_id is part of the key on purpose: the counters live
    in the application process, so a restart starts a new series while
    the old one lingers until it goes stale. Summing by service_name
    would merge two runs into one total.
    """
    out = {}
    missing_identity = []
    for transport, metric in ((t, m) for t in transports for m in
                              dict.fromkeys(m for m, _, _ in EXPECTED_BY_TRANSPORT[t])):
        promql = (
            f'{metric}{{namespace="{NAMESPACE}",service_name="{SERVICE}",'
            f'client_id={json.dumps(CLIENT)},transport={json.dumps(transport)}}}'
        )
        for item in query(thanos, token, promql):
            labels = item["metric"]
            instance = labels.get("service_instance_id")
            if not instance:
                missing_identity.append(
                    f"{metric}{{action={labels.get('action', '-')}}}")
                continue
            key = (
                metric,
                labels.get("decision"),
                labels.get("action", "-"),
                instance,
                labels.get("transport"),
            )
            out[key] = float(item["value"][1])
    return out, missing_identity


def instances(snap):
    return {k[3] for k in snap}


def value(snap, metric, decision, action, transport="rest"):
    """Return one exact series value; absence or ambiguity is not zero."""
    matches = [v for k, v in snap.items()
               if k[0] == metric and k[1] == decision and k[2] == action and k[4] == transport]
    if len(matches) != 1:
        return None
    return matches[0]


def identity_problems(snap, missing_identity, phase, expected_ids=None):
    """Validate each snapshot before comparing counter values."""
    problems = []
    if any(not math.isfinite(count) or count < 0 for count in snap.values()):
        problems.append(f"{phase}: counters must be finite, nonnegative numbers")
    if missing_identity:
        problems.append(
            f"{phase}: series without a service_instance_id: "
            f"{sorted(set(missing_identity))} - "
            "a restart cannot be told from a continuation")
    ids = instances(snap)
    if len(ids) > 1:
        problems.append(
            f"{phase}: multiple exporting instances {sorted(ids)} - "
            "this single-replica lab requires one stable instance. "
            "Wait for rollout completion and stale series to disappear, "
            "then take a new baseline; do not sum the instances.")
    if expected_ids is not None and ids != expected_ids:
        problems.append(
            f"{phase}: the exporting instance changed "
            f"({sorted(expected_ids)} -> {sorted(ids)}) - "
            "the counters cannot be compared across a restart "
            "or loss of series")
    return problems


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compare", action="store_true",
                        help="print the table without enforcing anything")
    parser.add_argument("--transport", choices=["rest", "mcp", "all"], default="rest")
    parser.add_argument("--wait", type=int, default=150,
                        help="seconds to wait for a scrape (default 150)")
    args = parser.parse_args()
    transports = ("rest", "mcp") if args.transport == "all" else (args.transport,)
    expected = [(m, d, a, t) for t in transports for m, d, a in EXPECTED_BY_TRANSPORT[t]]

    domain = os.environ.get("CLUSTER_DOMAIN") or oc(
        "get", "ingresses.config", "cluster", "-o", "jsonpath={.spec.domain}")
    thanos = "https://" + oc(
        "get", "route", "thanos-querier", "-n", "openshift-monitoring",
        "-o", "jsonpath={.spec.host}")
    token = oc("whoami", "-t")
    target = os.environ.get("TARGET_SECURED", f"https://target-api-secured-{NAMESPACE}.{domain}")
    keycloak = os.environ.get("KEYCLOAK_URL", f"https://keycloak-keycloak.{domain}")

    print("\nObservability pipeline check")
    print("============================\n")

    problems = []

    def reject_identity(errors):
        print("\n  FAILED:" if not args.compare else "\n  DIAGNOSTIC ONLY:")
        for error in errors:
            print(f"    - {error}")
        return 0 if args.compare else 1

    before, no_identity = snapshot(thanos, token, transports)
    errors = identity_problems(before, no_identity, "baseline")
    if errors:
        return reject_identity(errors)
    print(f"  baseline: {len(before)} series for {SERVICE}/{CLIENT} "
          f"in {NAMESPACE}")

    def absent(snap):
        return [f"{m}{{decision={d or '-'},action={a}}}"
                for m, d, a, t in expected if value(snap, m, d, a, t) is None]

    gaps = absent(before)
    if gaps:
        print(f"\n  No baseline yet for {gaps}.")
        print("  Sending warm-up traffic so the baseline covers every "
              "expected series...")
        if any(run_agents(target, keycloak, t) != 0 for t in transports):
            print("FAILED: warm-up traffic did not produce the expected decisions")
            return 1
        time.sleep(args.wait // 3)
        before, no_identity = snapshot(thanos, token, transports)
        errors = identity_problems(before, no_identity, "baseline after warm-up")
        if errors:
            return reject_identity(errors)
        gaps = absent(before)
        if gaps:
            print("\n  FAILED:")
            print(f"    - still no baseline for {gaps} after warm-up "
                  f"traffic. Those counters are not reaching Prometheus.")
            return 1
        print(f"  baseline after warm-up: {len(before)} series")

    print("\n  Generating traffic...")
    if any(run_agents(target, keycloak, t) != 0 for t in transports):
        problems.append("the agent did not demonstrate a scope violation - "
                        "nothing can be concluded from the counters")

    print(f"  waiting up to {args.wait}s for a scrape...")
    after = before
    baseline_ids = instances(before)
    deadline = time.time() + args.wait
    while time.time() < deadline:
        time.sleep(15)
        after, no_identity = snapshot(thanos, token, transports)
        errors = identity_problems(after, no_identity, "scrape", baseline_ids)
        if errors:
            return reject_identity(errors)
        if all((value(after, m, d, a, t) or 0) > (value(before, m, d, a, t) or 0)
               for m, d, a, t in expected):
            break

    print("\n  metric                        decision    action                   before  after")
    for metric, decision, action, transport in expected:
        b, a = value(before, metric, decision, action, transport), value(after, metric, decision, action, transport)
        shown_b = "-" if b is None else f"{b:.0f}"
        shown_a = "-" if a is None else f"{a:.0f}"
        mark = "+" if (a or 0) > (b or 0) else " "
        print(f"  {metric:30}{decision or '-':12}{action:25}{shown_b:>6}{shown_a:>7}  {mark}")
        if a is None:
            problems.append(f"{metric}{{decision={decision or '-'},"
                            f"action={action}}} is absent after the run")
        elif b is None or not a > b:
            problems.append(
                f"{metric}{{decision={decision or '-'},action={action}}} "
                f"did not advance ({shown_b} -> {shown_a})")

    print()
    if args.compare:
        return 0
    if problems:
        print("  FAILED:")
        for problem in problems:
            print(f"    - {problem}")
        return 1
    print("  PASS: every expected counter advanced on the same application instance.")
    return 0


def run_agents(target, keycloak, transport="rest"):
    """One authorized read and one refused read, against the lab's API."""
    if transport == "mcp":
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent"))
        import mcp_llm_agent as mcp
        mcp.SSL_CONTEXT = SSL_CONTEXT
        token, error = mcp.get_token(keycloak, os.environ.get("KEYCLOAK_REALM", "agents"),
                                    CLIENT, os.environ.get("CLIENT_SECRET", "deployment-agent-secret"))
        if error:
            return 1
        client = mcp.MCPClient(target.rstrip('/') + '/mcp', token)
        _, error = client.initialize()
        if error:
            return 1
        for tool, decision, is_error in [("list_deployments", "AUTHORIZED", False),
                                         ("list_secrets", "DENIED", True)]:
            result = client.call_tool_detailed(tool)
            if result['error'] or result['decision'] != decision or result['is_error'] is not is_error:
                return 1
        return 0
    agent = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "agent", "agent.py")
    result = subprocess.run(
        [sys.executable, agent, "--target", target,
         "--scenario", "scope-violation",
         "--realm", os.environ.get("KEYCLOAK_REALM", "agents"),
         "--keycloak-url", keycloak,
         "--client-id", CLIENT,
         "--client-secret", os.environ.get("CLIENT_SECRET", "deployment-agent-secret"),
         "--no-verify"],
        capture_output=True, text=True)
    print(f"    agent exited {result.returncode} "
          f"({'demonstrated' if result.returncode == 0 else 'see its output'})")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
