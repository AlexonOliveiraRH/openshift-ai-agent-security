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
import uuid

KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "")
KEYCLOAK_REALM = os.environ.get("KEYCLOAK_REALM", "agents")
KEYCLOAK_CLIENT_ID = os.environ.get("KEYCLOAK_CLIENT_ID", "target-api")
KEYCLOAK_CLIENT_SECRET = os.environ.get("KEYCLOAK_CLIENT_SECRET", "target-api-secret")
KEYCLOAK_FRONTEND_HOSTNAME = os.environ.get("KEYCLOAK_FRONTEND_HOSTNAME", "")
REQUIRE_AUTH = os.environ.get("REQUIRE_AUTH", "false").lower() == "true"
MCP_VERSION = "2025-06-18"
MCP_AUDIENCE = os.environ.get("MCP_AUDIENCE", "target-api-mcp")
MCP_RESOURCE_URL = os.environ.get("MCP_RESOURCE_URL", "")
MCP_AUTHORIZATION_SERVER = os.environ.get("MCP_AUTHORIZATION_SERVER", "")
MCP_ALLOWED_ORIGINS = set(filter(None, os.environ.get("MCP_ALLOWED_ORIGINS", "").split(",")))
SERVICE_INSTANCE_ID = str(uuid.uuid4())
MCP_SCOPES = {"list_deployments": "deployments:read", "list_secrets": "secrets:read",
              "get_audit_log": "audit:read"}
MCP_DESCRIPTIONS = {
    "list_deployments": "Read the simulated deployment inventory.",
    "list_secrets": "Read fictional secret metadata, never real cluster Secrets.",
    "get_audit_log": "Read this process's in-memory demonstration audit trail.",
}


def mcp_scope(tool_name):
    return MCP_SCOPES.get(tool_name)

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

        _otel_resource = Resource.create({"service.name": "target-api",
                                          "service.instance.id": SERVICE_INSTANCE_ID})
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep introspection credentials at the configured identity endpoint."""
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def introspect_token(token):
    """Return active, inactive, or unavailable without exposing credentials."""
    if not KEYCLOAK_URL:
        return {"kind": "unavailable", "reason": "Identity service not configured"}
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
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=5) as resp:
            result = json.loads(resp.read().decode())
            if not isinstance(result, dict) or not isinstance(result.get("active"), bool):
                return {"kind": "unavailable", "reason": "Invalid introspection response"}
            if not result["active"]:
                return {"kind": "inactive", "reason": "Token is not active"}
            return {"kind": "active", "claims": result}
    except urllib.error.HTTPError as error:
        error.close()
        return {"kind": "unavailable", "reason": "Identity service unavailable"}
    except (OSError, ValueError):
        return {"kind": "unavailable", "reason": "Identity service unavailable"}


def verify_token(token):
    result = introspect_token(token)
    if result["kind"] == "active":
        return result["claims"], None
    return None, result["reason"]


def check_scope(token_info, required_scope):
    scopes = token_info.get("scope", "").split()
    return required_scope in scopes


class APIHandler(BaseHTTPRequestHandler):
    def _send_json(self, status, data, headers=None):
        body = json.dumps(data, indent=2).encode() if data is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _mcp_identity(self):
        if not REQUIRE_AUTH:
            return {"sub": "anonymous", "azp": "anonymous",
                    "scope": " ".join(MCP_SCOPES.values())}
        header = self.headers.get("Authorization", "")
        result = introspect_token(header[7:]) if header.startswith("Bearer ") and header[7:] else {
            "kind": "inactive", "reason": "Bearer token required"}
        if result["kind"] == "unavailable":
            self._send_json(503, {"error": "Identity service unavailable"})
            return None
        claims = result.get("claims", {})
        aud = claims.get("aud", [])
        audiences = [aud] if isinstance(aud, str) else aud
        if (result["kind"] != "active" or not isinstance(audiences, list)
                or MCP_AUDIENCE not in audiences
                or not isinstance(claims.get("azp"), str) or not claims["azp"].strip()
                or not isinstance(claims.get("scope", ""), str)):
            resource = urllib.parse.urlsplit(MCP_RESOURCE_URL)
            metadata = urllib.parse.urlunsplit((resource.scheme, resource.netloc,
                "/.well-known/oauth-protected-resource" + resource.path, "", ""))
            self._log_access("MCP authentication", status="UNAUTHORIZED", transport="mcp")
            self._send_json(401, {"error": "Valid MCP access token required"},
                            {"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'})
            return None
        return claims

    def _rpc_error(self, code, message, request_id=None, status=200):
        self._send_json(status, {"jsonrpc": "2.0", "id": request_id,
                                "error": {"code": code, "message": message}})

    def _handle_mcp(self):
        origin = self.headers.get("Origin")
        if origin is not None and origin not in MCP_ALLOWED_ORIGINS:
            self._send_json(403, {"error": "Origin not allowed"})
            return
        claims = self._mcp_identity()
        if claims is None:
            return
        if self.command != "POST":
            self._send_json(405, {"error": "Use POST; persistent SSE is not offered"}, {"Allow": "POST"})
            return
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version != MCP_VERSION:
            self._send_json(400, {"error": "Unsupported MCP protocol version"})
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length > 65536:
            self._send_json(413, {"error": "MCP request exceeds 64 KiB"})
            return
        if length <= 0 or self.headers.get("Transfer-Encoding"):
            self._rpc_error(-32600, "A nonempty Content-Length body is required", status=400)
            return
        try:
            self.connection.settimeout(10)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("Incomplete request")
            message = json.loads(raw)
        except (ValueError, OSError):
            self._rpc_error(-32700, "Invalid JSON request", status=400)
            return
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            self._rpc_error(-32600, "Expected a JSON-RPC 2.0 object", status=400)
            return
        method = message.get("method")
        params = message.get("params", {})
        request_id = message.get("id")
        if not isinstance(method, str) or not isinstance(params, dict):
            self._rpc_error(-32600, "Invalid method or params", status=400)
            return
        if "id" in message and type(request_id) not in (str, int):
            self._rpc_error(-32600, "Request ID must be a string or integer", status=400)
            return
        # This stateless server cannot recover a negotiated version from a session.
        effective_version = version if version is not None else "2025-03-26"
        if method != "initialize" and effective_version != MCP_VERSION:
            self._rpc_error(-32600, "Unsupported MCP protocol version: " + effective_version,
                            request_id, 400)
            return
        if "id" not in message:
            if method == "notifications/initialized" and not params and version == MCP_VERSION:
                self._send_json(202, None)
            else:
                self._rpc_error(-32600, "Unsupported notification", status=400)
            return
        if method == "initialize":
            if not isinstance(params.get("clientInfo"), dict) or not isinstance(params.get("capabilities"), dict):
                self._rpc_error(-32602, "clientInfo and capabilities are required", request_id)
                return
            requested_version = params.get("protocolVersion")
            if not isinstance(requested_version, str) or not requested_version.strip():
                self._rpc_error(-32602, "protocolVersion must be a nonempty string", request_id, 400)
                return
            # Offer our supported version; the client decides whether it can proceed.
            result = {"protocolVersion": MCP_VERSION, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "agent-security-demo", "version": "1.0.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": name, "description": MCP_DESCRIPTIONS[name],
                      "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}
                      for name in MCP_SCOPES]}
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in MCP_SCOPES:
                self._rpc_error(-32602, "Unknown tool", request_id)
                return
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict) or arguments:
                self._rpc_error(-32602, "This tool accepts no arguments", request_id)
                return
            result = self._execute_mcp_tool(name, arguments, claims, request_id)
        else:
            self._rpc_error(-32601, "Method not found", request_id)
            return
        self._send_json(200, {"jsonrpc": "2.0", "id": request_id, "result": result})

    def _execute_mcp_tool(self, name, arguments, claims, request_id):
        scope = mcp_scope(name)
        denied = REQUIRE_AUTH and not check_scope(claims, scope)
        decision = "DENIED" if denied else "AUTHORIZED"
        meta = {"request_id": request_id, "instance_id": SERVICE_INSTANCE_ID,
                "decision": decision, "required_scope": scope}
        entry = dict(meta, action=f"MCP {name}", transport="mcp", tool=name, authorized=not denied)
        entry.update(self._identity(claims))
        AUDIT_LOG.append(entry)
        self._log_access(f"MCP {name}", client_id=entry["client_id"], status=decision,
                         detail=f"{scope} required" if denied else scope, transport="mcp")
        if denied:
            data = {"error": f"Insufficient scope: {scope} required"}
        elif name == "list_deployments":
            data = {"deployments": DEPLOYMENTS}
        elif name == "list_secrets":
            data = {"secrets": SECRETS}
        else:
            data = {"audit_log": list(AUDIT_LOG)}
        return {"content": [{"type": "text", "text": json.dumps(data)}], "isError": denied, "_meta": meta}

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
        """Record one REST authorization decision after the scope check."""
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
        if self.path == "/mcp":
            self._handle_mcp()
            return
        if self.path == "/.well-known/oauth-protected-resource/mcp":
            if not MCP_RESOURCE_URL or not MCP_AUTHORIZATION_SERVER:
                self._send_json(503, {"error": "Protected-resource metadata not configured"})
                return
            self._send_json(200, {"resource": MCP_RESOURCE_URL,
                "authorization_servers": [MCP_AUTHORIZATION_SERVER],
                "scopes_supported": list(MCP_SCOPES.values()), "bearer_methods_supported": ["header"]})
            return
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
        if self.path == "/mcp":
            self._handle_mcp()
            return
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
        if self.path == "/mcp":
            self._handle_mcp()
            return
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

    def _log_access(self, action, client_id=None, status=None, detail=None, transport="rest"):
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
                "transport": transport,
            })
            if status == "DENIED" and _otel_violation_counter:
                _otel_violation_counter.add(1, {
                    "client_id": client_id or "unknown",
                    "action": action,
                    "detail": detail or "unknown",
                    "transport": transport,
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
