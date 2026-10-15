"""
Target API - Simulates a sensitive infrastructure API that AI agents interact with.
Demonstrates the security gap when agents operate without identity controls.
"""

from http.server import HTTPServer, BaseHTTPRequestHandler
import json
import os
import urllib.request
import urllib.error
import urllib.parse

KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "")
KEYCLOAK_REALM = os.environ.get("KEYCLOAK_REALM", "agents")
KEYCLOAK_CLIENT_ID = os.environ.get("KEYCLOAK_CLIENT_ID", "target-api")
KEYCLOAK_CLIENT_SECRET = os.environ.get("KEYCLOAK_CLIENT_SECRET", "target-api-secret")
KEYCLOAK_FRONTEND_HOSTNAME = os.environ.get("KEYCLOAK_FRONTEND_HOSTNAME", "")
REQUIRE_AUTH = os.environ.get("REQUIRE_AUTH", "false").lower() == "true"

DEPLOYMENTS = [
    {"id": 1, "name": "payment-service", "replicas": 3, "status": "running"},
    {"id": 2, "name": "user-database", "replicas": 2, "status": "running"},
    {"id": 3, "name": "order-processor", "replicas": 5, "status": "running"},
]

SECRETS = [
    {"id": 1, "name": "db-credentials", "type": "Opaque"},
    {"id": 2, "name": "api-keys", "type": "Opaque"},
    {"id": 3, "name": "tls-cert-prod", "type": "kubernetes.io/tls"},
]

AUDIT_LOG = []

ENABLE_OTEL = os.environ.get("ENABLE_OTEL", "false").lower() == "true"
_otel_request_counter = None
_otel_violation_counter = None

if ENABLE_OTEL:
    try:
        from opentelemetry import metrics as otel_metrics
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.resources import Resource

        _otel_resource = Resource.create({"service.name": "target-api"})
        if "OTEL_EXPORTER_OTLP_ENDPOINT" not in os.environ:
            os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = (
                "http://otel-collector-collector.agent-demo.svc.cluster.local:4318"
            )
        _otel_exporter = OTLPMetricExporter()
        _otel_reader = PeriodicExportingMetricReader(
            _otel_exporter, export_interval_millis=5000,
        )
        otel_metrics.set_meter_provider(
            MeterProvider(resource=_otel_resource, metric_readers=[_otel_reader]),
        )
        _otel_meter = otel_metrics.get_meter("agent-security")
        _otel_request_counter = _otel_meter.create_counter(
            "agent_auth_requests",
            description="Agent authorization requests by decision",
        )
        _otel_violation_counter = _otel_meter.create_counter(
            "agent_scope_violations",
            description="Agent scope violation attempts",
        )
    except ImportError:
        ENABLE_OTEL = False


def verify_token(token):
    if not KEYCLOAK_URL:
        return None, "Keycloak URL not configured"
    introspect_url = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token/introspect"
    data = urllib.parse.urlencode({
        "token": token,
        "client_id": KEYCLOAK_CLIENT_ID,
        "client_secret": KEYCLOAK_CLIENT_SECRET,
    }).encode()
    req = urllib.request.Request(introspect_url, data=data)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    if KEYCLOAK_FRONTEND_HOSTNAME:
        req.add_header("X-Forwarded-Proto", "https")
        req.add_header("X-Forwarded-Host", KEYCLOAK_FRONTEND_HOSTNAME)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            result = json.loads(resp.read().decode())
            if not result.get("active", False):
                return None, "Token is not active"
            return result, None
    except urllib.error.HTTPError as e:
        return None, f"Token verification failed: {e.code}"
    except Exception as e:
        return None, f"Token verification error: {e}"


def check_scope(token_info, required_scope):
    scopes = token_info.get("scope", "").split()
    return required_scope in scopes


class APIHandler(BaseHTTPRequestHandler):
    def _send_json(self, status, data):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data, indent=2).encode())

    def _identity(self, token_info):
        """Who the caller is, as far as the token says. No verdict here."""
        if token_info is None:
            return {"agent": "UNAUTHENTICATED", "client_id": None, "scopes": ""}
        return {
            "agent": token_info.get(
                "preferred_username", token_info.get("sub", "unknown")
            ),
            "client_id": token_info.get("azp", token_info.get("sub", "unknown")),
            "scopes": token_info.get("scope", ""),
        }

    def _audit(self, token_info, decision, required_scope=None, error=None, note=None):
        """Record one authorization decision. Exactly one per request.

        _authenticate used to write the audit entry itself, with
        "authorized": True. That is a statement about authentication, logged
        before any scope check has run - so a request later refused for
        insufficient scope was already on record as authorized. Denials were
        then appended inconsistently: a refused secrets read added a second,
        contradicting entry, while a refused deployments write added nothing
        at all and left only the "authorized" one standing.

        The audit log is what the talk presents as the traceability
        evidence. It has to say what was decided, not what was attempted.
        """
        entry = {
            "action": self.command + " " + self.path,
            "decision": decision,
            "authorized": decision == "AUTHORIZED",
        }
        entry.update(self._identity(token_info))
        if required_scope:
            entry["required_scope"] = required_scope
        if error:
            entry["error"] = error
        if note:
            entry["note"] = note
        AUDIT_LOG.append(entry)

    def _authenticate(self):
        """Resolve the caller's identity. Authorization happens later."""
        if not REQUIRE_AUTH:
            return {
                "sub": "anonymous",
                "scope": "deployments:read deployments:write secrets:read secrets:write",
            }, None

        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return None, "Missing or invalid Authorization header"

        token = auth_header[7:]
        token_info, err = verify_token(token)
        if err:
            return None, err

        return token_info, None

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "healthy"})
            return

        if self.path == "/api/audit":
            self._send_json(200, {"audit_log": AUDIT_LOG})
            return

        token_info, err = self._authenticate()
        if err:
            self._log_access(f"GET {self.path}", status="UNAUTHORIZED", detail=err)
            self._audit(None, "UNAUTHENTICATED", error=err)
            self._send_json(401, {"error": err})
            return

        client_id = token_info.get("azp", token_info.get("sub", "unknown"))
        scopes = token_info.get("scope", "")

        if self.path == "/api/deployments":
            if REQUIRE_AUTH and not check_scope(token_info, "deployments:read"):
                self._log_access(f"GET {self.path}", client_id=client_id, status="DENIED", detail="deployments:read required")
                self._audit(token_info, "DENIED", required_scope="deployments:read")
                self._send_json(403, {"error": "Insufficient scope: deployments:read required"})
                return
            self._log_access(f"GET {self.path}", client_id=client_id, status="AUTHORIZED", detail=scopes)
            self._audit(token_info, "AUTHORIZED")
            self._send_json(200, {"deployments": DEPLOYMENTS})

        elif self.path == "/api/secrets":
            if REQUIRE_AUTH and not check_scope(token_info, "secrets:read"):
                self._log_access(f"GET {self.path}", client_id=client_id, status="DENIED", detail="secrets:read required")
                self._audit(token_info, "DENIED", required_scope="secrets:read")
                self._send_json(403, {"error": "Insufficient scope: secrets:read required. This attempt has been logged."})
                return
            self._log_access(f"GET {self.path}", client_id=client_id, status="AUTHORIZED", detail=scopes)
            self._audit(token_info, "AUTHORIZED")
            self._send_json(200, {"secrets": SECRETS})

        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        token_info, err = self._authenticate()
        if err:
            self._log_access(f"POST {self.path}", status="UNAUTHORIZED", detail=err)
            self._audit(None, "UNAUTHENTICATED", error=err)
            self._send_json(401, {"error": err})
            return

        client_id = token_info.get("azp", token_info.get("sub", "unknown"))
        scopes = token_info.get("scope", "")

        if self.path == "/api/deployments":
            if REQUIRE_AUTH and not check_scope(token_info, "deployments:write"):
                self._log_access(f"POST {self.path}", client_id=client_id, status="DENIED", detail="deployments:write required")
                self._audit(token_info, "DENIED", required_scope="deployments:write")
                self._send_json(403, {"error": "Insufficient scope: deployments:write required"})
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(content_length)) if content_length > 0 else {}
            new_dep = {"id": len(DEPLOYMENTS) + 1, "name": body.get("name", "new-service"), "replicas": body.get("replicas", 1), "status": "starting"}
            DEPLOYMENTS.append(new_dep)
            self._log_access(f"POST {self.path}", client_id=client_id, status="AUTHORIZED", detail=scopes)
            self._audit(token_info, "AUTHORIZED")
            self._send_json(201, {"created": new_dep})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_DELETE(self):
        token_info, err = self._authenticate()
        if err:
            self._log_access(f"DELETE {self.path}", status="UNAUTHORIZED", detail=err)
            self._audit(None, "UNAUTHENTICATED", error=err)
            self._send_json(401, {"error": err})
            return

        client_id = token_info.get("azp", token_info.get("sub", "unknown"))
        scopes = token_info.get("scope", "")

        if self.path.startswith("/api/deployments/"):
            if REQUIRE_AUTH and not check_scope(token_info, "deployments:write"):
                self._log_access(f"DELETE {self.path}", client_id=client_id, status="DENIED", detail="deployments:write required")
                self._audit(token_info, "DENIED", required_scope="deployments:write")
                self._send_json(403, {"error": "Insufficient scope: deployments:write required"})
                return
            dep_id = int(self.path.split("/")[-1])
            for i, d in enumerate(DEPLOYMENTS):
                if d["id"] == dep_id:
                    removed = DEPLOYMENTS.pop(i)
                    self._log_access(f"DELETE {self.path}", client_id=client_id, status="AUTHORIZED", detail=scopes)
                    self._audit(token_info, "AUTHORIZED")
                    self._send_json(200, {"deleted": removed})
                    return
            self._send_json(404, {"error": f"Deployment {dep_id} not found"})
        else:
            self._send_json(404, {"error": "Not found"})

    def _log_access(self, action, client_id=None, status=None, detail=None):
        parts = [f"[TARGET-API] {action}"]
        if client_id:
            parts.append(f"client={client_id}")
        else:
            parts.append("client=NONE")
        if status:
            parts.append(status)
        if detail:
            parts.append(f"({detail})")
        print(" | ".join(parts))
        if ENABLE_OTEL and _otel_request_counter:
            _otel_request_counter.add(1, {
                "client_id": client_id or "anonymous",
                "action": action,
                "decision": (status or "unknown").lower(),
            })
            if status == "DENIED" and _otel_violation_counter:
                _otel_violation_counter.add(1, {
                    "client_id": client_id or "unknown",
                    "action": action,
                    "detail": detail or "unknown",
                })

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "9090"))
    server = HTTPServer(("0.0.0.0", port), APIHandler)
    mode = "SECURED (RHBK)" if REQUIRE_AUTH else "UNSECURED (no auth)"
    print(f"Target API running on port {port} - Mode: {mode}")
    if ENABLE_OTEL:
        print(f"[OTEL] Metrics enabled -> {os.environ.get('OTEL_EXPORTER_OTLP_ENDPOINT', 'otel-collector-collector.agent-demo:4318')}")
    server.serve_forever()
