#!/usr/bin/env python3
"""Local contract tests and controlled external-service fixtures."""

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

    queries = 0

    @classmethod
    def phase(cls):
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
        "transport": "rest",
    }
    if decision is not None:
        labels["decision"] = decision
    return {"metric": labels, "value": [0, str(value)]}


def dataset(metric, phase):
    grew = phase >= 1
    later = phase >= 2
    auth, denied, viol = 10, 5, 5

    if MODE == "valid":
        return _standard(metric, auth + grew, denied + grew, viol + grew)

    if MODE == "partial_baseline":


        out = [series(metric, decision="authorized", value=auth + grew)] \
            if metric == "agent_auth_requests_total" else []
        if grew:
            out += _denials(metric, denied, viol)
        return out

    if MODE == "other_namespace":


        out = _standard(metric, auth, denied, viol)
        out += _standard(metric, auth + grew, denied + grew, viol + grew,
                         ns="another-team")
        return out

    if MODE == "other_client":
        out = _standard(metric, auth, denied, viol)
        out += _standard(metric, auth + grew, denied + grew, viol + grew,
                         client="outro-agente")
        return out

    if MODE == "denials_only":
        return _standard(metric, auth, denied + grew, viol + grew)

    if MODE == "missing_identity":
        return [dict(s, metric={k: v for k, v in s["metric"].items()
                                if k != "service_instance_id"})
                for s in _standard(metric, auth + grew, denied + grew,
                                   viol + grew)]

    if MODE == "restart":
        instance = "i2" if grew else "i1"
        return _standard(metric, auth + grew, denied + grew, viol + grew,
                         instance=instance)

    if MODE == "partial_instance_baseline":




        out = _standard(metric, auth, denied, viol, instance="i1")
        if metric == "agent_auth_requests_total":
            out.append(series(metric, decision="authorized",
                              action="GET /api/deployments",
                              instance="i2", value=auth))
            if grew:
                out.append(series(metric, decision="denied",
                                  action="GET /api/secrets",
                                  instance="i2", value=50))
        elif grew:
            out.append(series(metric, action="GET /api/secrets",
                              instance="i2", value=50))
        return out

    if MODE == "missing_identity_after":


        out = _standard(metric, auth + grew, denied + grew, viol + grew)
        if grew:
            out = [dict(x, metric={k: v for k, v in x["metric"].items()
                                   if not (k == "service_instance_id"
                                           and x["metric"].get("decision") == "denied")})
                   for x in out]
        return out

    if MODE == "delayed_growth":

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
SERVER = socketserver.TCPServer(("127.0.0.1", 0), Handler)
print(SERVER.server_address[1], flush=True)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
time.sleep(TTL)
