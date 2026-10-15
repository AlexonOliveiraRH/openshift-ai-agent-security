#!/usr/bin/env python3
"""A Thanos stand-in for the metric-verifier tests.

It holds series for two namespaces and two clients, and it *honours the
query's label selectors*. An earlier version returned the same constant
values whatever was asked, which meant the "another namespace moved"
test passed even with the verifier's filters removed - the test could
not have caught the regression its name describes.

Usage: python3 tests/_fake_thanos.py <scenario> <seconds-to-live>

Scenarios, each a way a loose check says yes when the answer is no:

  valido              everything the scenario produces advances
  baseline_parcial    the baseline has only `authorized`; the denial and
                      the violation appear for the first time afterwards
  outro_namespace     another namespace's identical series advance while
                      this lab's stand still
  outro_cliente       another client's series advance; deployment-agent
                      does not
  somente_negacoes    denials move, the authorized read does not
  sem_instancia       the series carry no service_instance_id
  reinicio            the exporting instance changes mid-run
  chegada_tardia      only `authorized` has advanced at the first scrape;
                      the rest arrive at the second
"""

import http.server
import json
import re
import socketserver
import sys
import threading
import time
import urllib.parse

MODE = sys.argv[1]
TTL = float(sys.argv[2]) if len(sys.argv) > 2 else 60

LAB_NS = "agent-demo"
LAB_CLIENT = "deployment-agent"
SNAPSHOT_QUERIES = 2      # the verifier asks for two distinct metrics


class State:
    """Counts how many snapshots have been served, so a scenario can
    answer differently before and after the traffic."""

    queries = 0

    @classmethod
    def phase(cls):
        """0 = baseline, 1 = first scrape after traffic, 2+ = later."""
        return cls.queries // SNAPSHOT_QUERIES


def series(metric, *, ns=LAB_NS, client=LAB_CLIENT, decision=None,
           action="GET /api/deployments", instance="i1", value=0):
    labels = {
        "__name__": metric,
        "namespace": ns,
        "service_name": "target-api",
        "client_id": client,
        "action": action,
        "service_instance_id": instance,
    }
    if decision is not None:
        labels["decision"] = decision
    return {"metric": labels, "value": [0, str(value)]}


def dataset(metric, phase):
    """Every series this scenario has, before selectors are applied."""
    grew = phase >= 1
    later = phase >= 2
    auth, denied, viol = 10, 5, 5

    if MODE == "valido":
        return _standard(metric, auth + grew, denied + grew, viol + grew)

    if MODE == "baseline_parcial":
        # authorized exists from the start; the other two appear only
        # after the traffic, so their first value looks like growth.
        out = [series(metric, decision="authorized", value=auth + grew)] \
            if metric == "agent_auth_requests_total" else []
        if grew:
            out += _denials(metric, denied, viol)
        return out

    if MODE == "outro_namespace":
        # the lab's series stand still; an identical set in another
        # namespace advances
        out = _standard(metric, auth, denied, viol)
        out += _standard(metric, auth + grew, denied + grew, viol + grew,
                         ns="outra-equipe")
        return out

    if MODE == "outro_cliente":
        out = _standard(metric, auth, denied, viol)
        out += _standard(metric, auth + grew, denied + grew, viol + grew,
                         client="outro-agente")
        return out

    if MODE == "somente_negacoes":
        return _standard(metric, auth, denied + grew, viol + grew)

    if MODE == "sem_instancia":
        return [dict(s, metric={k: v for k, v in s["metric"].items()
                                if k != "service_instance_id"})
                for s in _standard(metric, auth + grew, denied + grew,
                                   viol + grew)]

    if MODE == "reinicio":
        instance = "i2" if grew else "i1"
        return _standard(metric, auth + grew, denied + grew, viol + grew,
                         instance=instance)

    if MODE == "chegada_tardia":
        # at the first scrape only `authorized` has moved
        return _standard(metric, auth + grew,
                         denied + later, viol + later)

    return []


def _standard(metric, auth, denied, viol, *, ns=LAB_NS, client=LAB_CLIENT,
              instance="i1"):
    if metric == "agent_auth_requests_total":
        return [
            series(metric, ns=ns, client=client, instance=instance,
                   decision="authorized", action="GET /api/deployments",
                   value=auth),
            series(metric, ns=ns, client=client, instance=instance,
                   decision="denied", action="GET /api/secrets",
                   value=denied),
        ]
    return [series(metric, ns=ns, client=client, instance=instance,
                   action="GET /api/secrets", value=viol)]


def _denials(metric, denied, viol):
    if metric == "agent_auth_requests_total":
        return [series(metric, decision="denied", action="GET /api/secrets",
                       value=denied)]
    return [series(metric, action="GET /api/secrets", value=viol)]


def apply_selectors(items, selectors):
    """Filter as a real Prometheus would, on label=value pairs."""
    out = []
    for item in items:
        if all(item["metric"].get(k) == v for k, v in selectors.items()):
            out.append(item)
    return out


def parse(promql):
    metric = promql.split("{")[0].strip()
    selectors = dict(re.findall(r'(\w+)="([^"]*)"', promql))
    return metric, selectors


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        promql = urllib.parse.parse_qs(
            urllib.parse.urlparse(self.path).query).get("query", [""])[0]
        metric, selectors = parse(promql)
        phase = State.phase()
        State.queries += 1
        result = apply_selectors(dataset(metric, phase), selectors)
        body = json.dumps({"status": "success",
                           "data": {"resultType": "vector",
                                    "result": result}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


socketserver.TCPServer.allow_reuse_address = True
SERVER = socketserver.TCPServer(("127.0.0.1", 9411), Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
time.sleep(TTL)
