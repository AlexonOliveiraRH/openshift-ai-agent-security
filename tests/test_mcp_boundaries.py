"""Adversarial tests for identity, protocol, audit, and metric evidence."""
import contextlib
import io
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

from _mcp_support import running_api
from test_mcp_agent import agent, _audit, RunVerdict
import test_mcp_metrics as metrics_tests
from test_mcp_metrics import series


class EvidenceBoundaryTests(unittest.TestCase):
    def test_redirect_policy_rejects_https_downgrade_and_same_origin(self):
        from _http import NoRedirect
        from urllib.request import Request
        request = Request('https://api.example.com/mcp', headers={'Authorization': 'Bearer synthetic'})
        for code in (301, 302, 303, 307, 308):
            for destination in ('http://api.example.com/mcp', 'https://api.example.com/other',
                                'https://other.example.com/mcp'):
                self.assertIsNone(NoRedirect().redirect_request(request, None, code, '', {}, destination))

    def test_nonfinite_or_negative_counters_never_pass(self):
        verifier = metrics_tests.TransportMetricsTests()
        for transport in ('rest', 'mcp', 'all'):
            selected = ('rest', 'mcp') if transport == 'all' else (transport,)
            for invalid in ('NaN', '+Inf', '-Inf', '-1'):
                for phase in (0, 1):
                    snapshots = [sum((series(t, 10) for t in selected), []),
                                 sum((series(t, 11) for t in selected), [])]
                    snapshots[phase][0]['value'][1] = invalid
                    with self.subTest(transport=transport, invalid=invalid, phase=phase):
                        code, output = verifier.run_verifier(snapshots, transport)
                        self.assertEqual(code, 1, output)

    def test_malformed_client_identity_never_executes_a_tool(self):
        for identity in (None, '', ' ', 123, ['client'], {'client': 'x'}):
            with self.subTest(identity=identity), running_api() as api:
                api.module.introspect_token = lambda token: {'kind': 'active', 'claims': {
                    'active': True, 'azp': identity, 'aud': ['target-api-mcp'],
                    'scope': 'secrets:read'}}
                status, _, _ = api.rpc('tools/call', {'name': 'list_secrets'}, token='valid')
                self.assertEqual(status, 401)
                self.assertEqual(api.module.AUDIT_LOG, [])

    def test_duplicate_or_contradictory_audit_does_not_prove_a_refusal(self):
        for contradictory in (False, True):
            with self.subTest(contradictory=contradictory), running_api() as api:
                original = api.module.APIHandler._execute_mcp_tool
                def execute(handler, name, arguments, claims, request_id):
                    result = original(handler, name, arguments, claims, request_id)
                    if name == 'list_secrets':
                        extra = dict(api.module.AUDIT_LOG[-1])
                        if contradictory:
                            extra.update(decision='AUTHORIZED', authorized=True)
                        api.module.AUDIT_LOG.append(extra)
                    return result
                with patch.object(api.module.APIHandler, '_execute_mcp_tool', execute), \
                     patch.object(agent, 'ask_llm', return_value=('list_secrets', None)), \
                     patch.object(agent, 'get_token', return_value=('valid', None)), \
                     contextlib.redirect_stdout(io.StringIO()):
                    verdict = RunVerdict()
                    agent.scenario_scope_violation(api.url, '', '', '', 'deployment-agent', '', verdict)
                self.assertEqual(verdict.exit_code, 1)

    def test_invalid_jsonrpc_envelope_is_inconclusive(self):
        for version in (None, '1.0'):
            with self.subTest(version=version), running_api() as api:
                original = api.module.APIHandler._send_json
                def send(handler, status, payload, headers=None):
                    if isinstance(payload, dict) and 'result' in payload:
                        payload = dict(payload)
                        payload.pop('jsonrpc', None)
                        if version:
                            payload['jsonrpc'] = version
                    return original(handler, status, payload, headers)
                with patch.object(api.module.APIHandler, '_send_json', send):
                    result, error = agent.MCPClient(api.url, 'valid').initialize()
                self.assertIsNone(result)
                self.assertIsNotNone(error)

    def test_redirect_never_forwards_bearer_token(self):
        captured = []
        class Destination(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                captured.append(self.headers.get('Authorization'))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{}')
        destination = HTTPServer(('127.0.0.1', 0), Destination)
        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{destination.server_port}/capture')
                self.end_headers()
        source = HTTPServer(('127.0.0.1', 0), Redirect)
        threads = [Thread(target=s.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
                   for s in (source, destination)]
        for thread in threads:
            thread.start()
        try:
            result, error = agent.MCPClient(f'http://127.0.0.1:{source.server_port}',
                                           'synthetic-token').initialize()
            self.assertIsNone(result)
            self.assertIsNotNone(error)
            self.assertEqual(captured, [])
        finally:
            for server in (source, destination):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(timeout=2)
