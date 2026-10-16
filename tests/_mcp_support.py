"""Local contract tests and controlled external-service fixtures."""
from contextlib import contextmanager
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
from http.server import HTTPServer
from threading import Thread
from unittest.mock import patch
import http.client
import json
import os

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def running_api(secured=True):
    spec = spec_from_file_location('mcp_test_api', ROOT / 'target-api/app.py')
    module = module_from_spec(spec)
    with patch.dict(os.environ, {'ENABLE_OTEL': 'false'}):
        spec.loader.exec_module(module)
    module.REQUIRE_AUTH = secured
    module.MCP_RESOURCE_URL = 'https://api.example.com/mcp'
    module.MCP_AUTHORIZATION_SERVER = 'https://identity.example.com/realms/agents'
    claims = {'active': True, 'azp': 'deployment-agent', 'sub': 'sa-1',
              'aud': ['target-api-mcp'], 'scope': 'deployments:read audit:read'}

    def introspect(token):
        if token == 'unavailable':
            return {'kind': 'unavailable', 'reason': 'Identity service unavailable'}
        if token == 'inactive':
            return {'kind': 'inactive', 'reason': 'Inactive token'}
        c = dict(claims)
        if token == 'wrong-audience':
            c['aud'] = 'another-api'
        if token == 'no-audit':
            c['scope'] = 'deployments:read'
        return {'kind': 'active', 'claims': c}

    module.introspect_token = introspect
    server = HTTPServer(('127.0.0.1', 0), module.APIHandler)
    thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
    thread.start()

    class API:
        url = f'http://127.0.0.1:{server.server_port}/mcp'

        def request(self, body=None, token=None, method='POST', path='/mcp', headers=None):
            h = {'Content-Type': 'application/json',
                 'Accept': 'application/json, text/event-stream',
                 'MCP-Protocol-Version': '2025-06-18'}
            if token:
                h['Authorization'] = f'Bearer {token}'
            h.update(headers or {})
            # A None value explicitly omits a default header for protocol tests.
            h = {name: value for name, value in h.items() if value is not None}
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                conn.request(method, path, body=body, headers=h)
                response = conn.getresponse()
                data = response.read()
                return response.status, dict(response.headers), json.loads(data) if data else None
            finally:
                conn.close()

        def rpc(self, method, params=None, token=None, request_id='t1', origin=None):
            payload = {'jsonrpc': '2.0', 'method': method, 'params': params or {}}
            if request_id is not None:
                payload['id'] = request_id
            return self.request(json.dumps(payload), token=token,
                                headers={'Origin': origin} if origin else {})

    api = API()
    api.module = module
    try:
        yield api
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
