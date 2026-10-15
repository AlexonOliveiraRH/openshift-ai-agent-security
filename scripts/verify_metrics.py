#!/usr/bin/env python3
"""Verifica o caminho das métricas geradas pela demonstração REST.

verify.sh e verify.yml verificam recursos e endpoints, não o transporte
das métricas. Um ServiceMonitor pode existir sem coletar a porta correta.
Esta ferramenta consulta os contadores no Thanos antes e depois de gerar
tráfego autorizado e negado, com filtros de namespace, serviço e cliente.

Um Prometheus sem séries não é um baseline: a primeira coleta pode trazer
contagens antigas do processo. Somar clientes, ações ou instâncias também
pode esconder ausência de dados, reinícios ou tráfego alheio ao cenário.

O verificador preserva os rótulos e exige uma única instância exportadora,
como previsto no lab de uma réplica. Cada série esperada precisa existir
no baseline. A identidade deve continuar presente e inalterada em TODOS
os snapshots medidos, inclusive os intermediários. Uma soma de instâncias
não demonstra continuidade e não é aceita.

    python3 scripts/verify_metrics.py            # verificação de aceitação
    python3 scripts/verify_metrics.py --compare  # somente diagnóstico

No modo padrão, sai com 0 somente quando todas as expectativas se cumprem.
--compare é apenas diagnóstico: seu código 0 não representa aceitação.
Não execute outros agentes com o mesmo client_id durante a medição: os
contadores são agregados e não têm correlação individual por execução.
"""

import argparse
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

NAMESPACE = os.environ.get("AGENT_NAMESPACE", "agent-demo")
SERVICE = "target-api"

CLIENT = "deployment-agent"

# The exact series the scope-violation scenario produces, named one by
# one. Summing a metric across clients and actions throws away what the
# labels were kept for: another client's traffic, or this client calling
# something else, satisfied a total just as well as the call the
# scenario is about.
#
# Each entry is (metric, decision, action) - decision None where the
# metric does not carry one.
EXPECTED = [
    ("agent_auth_requests_total", "authorized", "GET /api/deployments"),
    ("agent_auth_requests_total", "denied", "GET /api/secrets"),
    ("agent_scope_violations_total", None, "GET /api/secrets"),
]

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
        with urllib.request.urlopen(request, timeout=30, context=SSL_CONTEXT) as response:
            payload = json.load(response)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        sys.exit(f"ERROR: cannot query Thanos: {exc}")
    if payload.get("status") != "success":
        sys.exit(f"ERROR: Thanos rejected the query: {payload}")
    return payload["data"]["result"]


def snapshot(thanos, token):
    """Per-series counts, keyed by the labels that make a series itself.

    service_instance_id is part of the key on purpose: the counters live
    in the application process, so a restart starts a new series while
    the old one lingers until it goes stale. Summing by service_name
    would merge two runs into one total.
    """
    out = {}
    missing_identity = []
    # EXPECTED names the same metric under several decisions; query each
    # metric once, scoped to this lab's namespace, service and client.
    for metric in dict.fromkeys(m for m, _, _ in EXPECTED):
        promql = (
            f'{metric}{{namespace="{NAMESPACE}",service_name="{SERVICE}",'
            f'client_id="{CLIENT}"}}'
        )
        for item in query(thanos, token, promql):
            labels = item["metric"]
            instance = labels.get("service_instance_id")
            if not instance:
                # Without it there is no way to tell a restart from a
                # continuation. Substituting "?" made every such series
                # look like the same one.
                missing_identity.append(
                    f"{metric}{{action={labels.get('action', '-')}}}")
                continue
            key = (
                metric,
                labels.get("decision"),
                labels.get("action", "-"),
                instance,
            )
            out[key] = float(item["value"][1])
    return out, missing_identity


def instances(snap):
    return {k[3] for k in snap}


def value(snap, metric, decision, action):
    """Valor de uma única série; ausência ou ambiguidade não são zero."""
    matches = [v for k, v in snap.items()
               if k[0] == metric and k[1] == decision and k[2] == action]
    if len(matches) != 1:
        return None
    return matches[0]


def identity_problems(snap, missing_identity, phase, expected_ids=None):
    """Valida cada snapshot antes de usar seus valores na comparação."""
    problems = []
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
    parser.add_argument("--wait", type=int, default=150,
                        help="seconds to wait for a scrape (default 150)")
    args = parser.parse_args()

    domain = os.environ.get("CLUSTER_DOMAIN") or oc(
        "get", "ingresses.config", "cluster", "-o", "jsonpath={.spec.domain}")
    thanos = "https://" + oc(
        "get", "route", "thanos-querier", "-n", "openshift-monitoring",
        "-o", "jsonpath={.spec.host}")
    token = oc("whoami", "-t")
    target = f"https://target-api-secured-{NAMESPACE}.{domain}"
    keycloak = f"https://keycloak-keycloak.{domain}"

    print("\nObservability pipeline check")
    print("============================\n")

    problems = []

    def reject_identity(errors):
        print("\n  FAILED:" if not args.compare else "\n  DIAGNOSTIC ONLY:")
        for error in errors:
            print(f"    - {error}")
        return 0 if args.compare else 1

    before, no_identity = snapshot(thanos, token)
    errors = identity_problems(before, no_identity, "baseline")
    if errors:
        return reject_identity(errors)
    print(f"  baseline: {len(before)} series for {SERVICE}/{CLIENT} "
          f"in {NAMESPACE}")

    # A baseline is only a baseline for the series it contains. Having
    # *some* series while `denied` and the violations are still missing
    # meant their first appearance later read as this run's traffic.
    def absent(snap):
        return [f"{m}{{decision={d or '-'},action={a}}}"
                for m, d, a in EXPECTED if value(snap, m, d, a) is None]

    gaps = absent(before)
    if gaps:
        print(f"\n  No baseline yet for {gaps}.")
        print("  Sending warm-up traffic so the baseline covers every "
              "expected series...")
        run_agents(target, keycloak)
        time.sleep(args.wait // 3)
        before, no_identity = snapshot(thanos, token)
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
    if run_agents(target, keycloak) != 0:
        problems.append("the agent did not demonstrate a scope violation - "
                        "nothing can be concluded from the counters")

    print(f"  waiting up to {args.wait}s for a scrape...")
    after = before
    baseline_ids = instances(before)
    deadline = time.time() + args.wait
    while time.time() < deadline:
        time.sleep(15)
        after, no_identity = snapshot(thanos, token)
        errors = identity_problems(after, no_identity, "scrape", baseline_ids)
        if errors:
            return reject_identity(errors)
        # Wait for *all* of them. Stopping at the first increase
        # reported a failure while the rest were still in flight, with
        # time left on the clock.
        if all((value(after, m, d, a) or 0) > (value(before, m, d, a) or 0)
               for m, d, a in EXPECTED):
            break

    print("\n  metric                        decision    action                   before  after")
    for metric, decision, action in EXPECTED:
        b, a = value(before, metric, decision, action), value(after, metric, decision, action)
        shown_b = "-" if b is None else f"{b:.0f}"
        shown_a = "-" if a is None else f"{a:.0f}"
        mark = "+" if (a or 0) > (b or 0) else " "
        print(f"  {metric:30}{decision or '-':12}{action:25}{shown_b:>6}{shown_a:>7}  {mark}")
        if a is None:
            problems.append(f"{metric}{{decision={decision or '-'},"
                            f"action={action}}} is absent after the run")
        elif b is None or a <= b:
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
    print("  PASS: this run's traffic reached Prometheus, on the same "
          "instances, and every expected counter advanced.")
    return 0


def run_agents(target, keycloak):
    """One authorized read and one refused read, against the lab's API."""
    agent = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "agent", "agent.py")
    result = subprocess.run(
        [sys.executable, agent, "--target", target,
         "--scenario", "scope-violation",
         "--keycloak-url", keycloak,
         "--client-id", "deployment-agent",
         "--client-secret", "deployment-agent-secret",
         "--no-verify"],
        capture_output=True, text=True)
    print(f"    agent exited {result.returncode} "
          f"({'demonstrated' if result.returncode == 0 else 'see its output'})")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
