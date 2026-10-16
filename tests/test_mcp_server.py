"""Local contract tests and controlled external-service fixtures."""
import json
import unittest
from unittest.mock import Mock
from _mcp_support import running_api


class MCPServerTests(unittest.TestCase):
    def test_initialize_requires_identity(self):
        with running_api() as api:
            status, headers, _ = api.rpc('initialize')
            self.assertEqual(status, 401)
            self.assertIn('resource_metadata=', headers['WWW-Authenticate'])
            self.assertEqual(api.module.AUDIT_LOG, [])

    def test_invalid_credentials_and_issuer_outage_do_not_execute(self):
        for token, expected in [('inactive', 401), ('wrong-audience', 401), ('unavailable', 503)]:
            with self.subTest(token=token), running_api() as api:
                status, _, _ = api.rpc('tools/call', {'name': 'list_secrets'}, token=token)
                self.assertEqual(status, expected)
                self.assertEqual(api.module.AUDIT_LOG, [])

    def test_discovery_does_not_grant_permission(self):
        with running_api() as api:
            status, _, body = api.rpc('tools/list', token='valid')
            self.assertEqual(status, 200)
            self.assertEqual({t['name'] for t in body['result']['tools']},
                             {'list_deployments', 'list_secrets', 'get_audit_log'})
            status, _, body = api.rpc('tools/call', {'name': 'list_secrets'}, token='valid')
            result = body['result']
            self.assertEqual(status, 200)
            self.assertTrue(result['isError'])
            self.assertEqual(result['_meta']['decision'], 'DENIED')
            self.assertEqual(result['_meta']['required_scope'], 'secrets:read')
            self.assertNotIn('db-credentials', json.dumps(result))
            self.assertEqual(len(api.module.AUDIT_LOG), 1)
            self.assertEqual(api.module.AUDIT_LOG[0]['decision'], 'DENIED')

    def test_audit_read_requires_scope_and_records_itself(self):
        with running_api() as api:
            _, _, denied = api.rpc('tools/call', {'name': 'get_audit_log'}, token='no-audit')
            self.assertTrue(denied['result']['isError'])
            _, _, body = api.rpc('tools/call', {'name': 'get_audit_log'}, token='valid', request_id='audit-2')
            result = body['result']
            entries = json.loads(result['content'][0]['text'])['audit_log']
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[-1]['request_id'], 'audit-2')
            self.assertEqual(entries[-1]['instance_id'], result['_meta']['instance_id'])
            self.assertEqual(entries[-1]['decision'], 'AUTHORIZED')
            self.assertNotIn('Bearer', json.dumps(entries))

    def test_origin_version_and_size_fail_before_tool_execution(self):
        cases = [({'Origin': 'https://evil.example'}, 403),
                 ({'MCP-Protocol-Version': '1900-01-01'}, 400)]
        for headers, expected in cases:
            with running_api() as api:
                status, _, _ = api.request(json.dumps({'jsonrpc': '2.0', 'id': 'x',
                    'method': 'tools/call', 'params': {'name': 'list_secrets'}}), token='valid', headers=headers)
                self.assertEqual(status, expected)
                self.assertEqual(api.module.AUDIT_LOG, [])
        with running_api() as api:
            self.assertEqual(api.request(' ' * 65537, token='valid')[0], 413)

    def test_malformed_rpc_and_arguments_do_not_execute(self):
        for body in ['{', '[]', '{"jsonrpc":"2.0","id":null,"method":"tools/list"}',
                     json.dumps({'jsonrpc': '2.0', 'id': 'x', 'method': 'tools/call',
                                 'params': {'name': 'list_secrets', 'arguments': {'unexpected': 1}}})]:
            with self.subTest(body=body), running_api() as api:
                _, _, result = api.request(body, token='valid')
                self.assertIn('error', result)
                self.assertEqual(api.module.AUDIT_LOG, [])

    def test_initialization_notification_and_get(self):
        with running_api() as api:
            status, _, body = api.rpc('initialize', {'protocolVersion': '2025-06-18',
                'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}, token='valid')
            self.assertEqual(status, 200)
            self.assertEqual(body['result']['protocolVersion'], '2025-06-18')
            self.assertEqual(api.rpc('notifications/initialized', token='valid', request_id=None)[::2], (202, None))
            self.assertEqual(api.request(method='GET', token='valid')[0], 405)
            self.assertEqual(api.request(method='GET')[0], 401)

    def test_metadata_uses_configured_resource_not_host(self):
        with running_api() as api:
            status, _, body = api.request(method='GET', path='/.well-known/oauth-protected-resource/mcp',
                                          headers={'Host': 'attacker.invalid'})
            self.assertEqual(status, 200)
            self.assertEqual(body['resource'], 'https://api.example.com/mcp')
            self.assertEqual(body['authorization_servers'], ['https://identity.example.com/realms/agents'])

    def test_unsecured_tools_use_only_simulated_resources(self):
        with running_api(secured=False) as api:
            _, _, body = api.rpc('tools/call', {'name': 'list_secrets'})
            self.assertFalse(body['result']['isError'])
            self.assertEqual(json.loads(body['result']['content'][0]['text'])['secrets'], api.module.SECRETS)
            self.assertEqual(api.module.AUDIT_LOG[0]['client_id'], 'anonymous')

    def test_metrics_keep_transport_and_exclude_request_ids(self):
        with running_api() as api:
            api.module.ENABLE_OTEL = True
            counter = api.module._otel_request_counter = Mock()
            violation = api.module._otel_violation_counter = Mock()
            api.rpc('tools/call', {'name': 'list_secrets'}, token='valid', request_id='not-a-label')
            self.assertEqual(counter.call_count, 0)
            labels = counter.add.call_args.args[1]
            self.assertEqual(labels['transport'], 'mcp')
            self.assertEqual(labels['action'], 'MCP list_secrets')
            self.assertNotIn('request_id', labels)
            self.assertEqual(violation.add.call_count, 1)
