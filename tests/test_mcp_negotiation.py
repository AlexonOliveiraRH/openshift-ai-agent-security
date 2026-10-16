"""Exercise MCP version negotiation and the unchanged authorization boundary."""
import json
import unittest

from _mcp_support import running_api


def initialize(api, version, include_version=True):
    params = {'capabilities': {}, 'clientInfo': {'name': 'version-test', 'version': '1'}}
    if include_version:
        params['protocolVersion'] = version
    return api.request(json.dumps({'jsonrpc': '2.0', 'id': 'init-1',
                                  'method': 'initialize', 'params': params}),
                       token='valid', headers={'MCP-Protocol-Version': None})


class MCPVersionNegotiationTests(unittest.TestCase):
    def test_initialize_offers_supported_version_when_client_proposes_another(self):
        for requested in ('2025-03-26', '2025-11-25'):
            with self.subTest(requested=requested), running_api() as api:
                status, _, body = initialize(api, requested)
                self.assertEqual(status, 200, body)
                self.assertEqual(body['id'], 'init-1')
                self.assertEqual(body['result']['protocolVersion'], '2025-06-18')
                self.assertEqual(api.module.AUDIT_LOG, [])

    def test_initialize_without_version_header_keeps_matching_version(self):
        with running_api() as api:
            status, _, body = initialize(api, '2025-06-18')
            self.assertEqual(status, 200, body)
            self.assertEqual(body['result']['protocolVersion'], '2025-06-18')

    def test_initialize_requires_a_nonempty_string_version(self):
        for value in (None, '', ' ', 20250618, True, [], {}):
            with self.subTest(value=value), running_api() as api:
                status, _, body = initialize(api, value)
                self.assertEqual(status, 400, body)
                self.assertEqual(body['error']['code'], -32602)
                self.assertNotIn('result', body)
                self.assertEqual(api.module.AUDIT_LOG, [])
        with running_api() as api:
            status, _, body = initialize(api, None, include_version=False)
            self.assertEqual(status, 400, body)
            self.assertEqual(body['error']['code'], -32602)

    def test_negotiated_version_preserves_discovery_and_scope_enforcement(self):
        with running_api() as api:
            status, _, body = initialize(api, '2025-11-25')
            self.assertEqual(status, 200, body)
            self.assertEqual(body['result']['protocolVersion'], '2025-06-18')
            self.assertEqual(api.rpc('notifications/initialized', token='valid',
                                     request_id=None)[::2], (202, None))
            status, _, catalog = api.rpc('tools/list', token='valid')
            self.assertEqual(status, 200)
            self.assertEqual({tool['name'] for tool in catalog['result']['tools']},
                             {'list_deployments', 'list_secrets', 'get_audit_log'})
            status, _, denied = api.rpc('tools/call', {'name': 'list_secrets'}, token='valid')
            self.assertEqual(status, 200)
            self.assertTrue(denied['result']['isError'])
            self.assertEqual(denied['result']['_meta']['required_scope'], 'secrets:read')
            self.assertEqual(api.module.AUDIT_LOG[-1]['decision'], 'DENIED')

    def test_missing_post_initialization_header_defaults_to_unsupported_legacy_version(self):
        with running_api() as api:
            self.assertEqual(initialize(api, '2025-06-18')[0], 200)
            status, _, body = api.request(json.dumps({'jsonrpc': '2.0', 'id': 'tool-1',
                'method': 'tools/call', 'params': {'name': 'list_secrets'}}), token='valid',
                headers={'MCP-Protocol-Version': None})
            self.assertEqual(status, 400)
            self.assertIn('2025-03-26', body['error']['message'])
            self.assertEqual(api.module.AUDIT_LOG, [])

    def test_unsupported_explicit_header_still_rejects_tool_execution(self):
        with running_api() as api:
            status, _, body = api.request(json.dumps({'jsonrpc': '2.0', 'id': 'tool-1',
                'method': 'tools/call', 'params': {'name': 'list_secrets'}}), token='valid',
                headers={'MCP-Protocol-Version': '2025-11-25'})
            self.assertEqual(status, 400)
            self.assertEqual(api.module.AUDIT_LOG, [])

    def test_invalid_request_ids_are_not_echoed_in_missing_header_errors(self):
        for request_id in ({}, [], True, None, 1.5):
            with self.subTest(request_id=request_id), running_api() as api:
                status, _, body = api.request(json.dumps({'jsonrpc': '2.0',
                    'id': request_id, 'method': 'ping'}), token='valid',
                    headers={'MCP-Protocol-Version': None})
                self.assertEqual(status, 400)
                self.assertIsNone(body['id'])
                self.assertEqual(body['error']['code'], -32600)
                self.assertIn('Request ID', body['error']['message'])
                self.assertEqual(api.module.AUDIT_LOG, [])
