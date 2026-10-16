"""Local contract tests and controlled external-service fixtures."""
import contextlib
import importlib.util
import io
import json
import sys
import unittest
from unittest.mock import patch
from _mcp_support import ROOT, running_api

sys.path.insert(0, str(ROOT / 'agent'))
import _audit
import mcp_llm_agent as agent
from _verdict import RunVerdict


class MCPAuditTests(unittest.TestCase):
    def test_correlation_rejects_other_calls_and_processes(self):
        entry = {'client_id': 'deployment-agent', 'tool': 'list_secrets',
                 'request_id': 'current', 'instance_id': 'p1', 'decision': 'DENIED',
                 'transport': 'mcp', 'required_scope': 'secrets:read', 'authorized': False}
        for field, bad in [('client_id', 'another'), ('tool', 'list_deployments'),
                           ('request_id', 'old'), ('instance_id', 'p2'),
                           ('decision', 'AUTHORIZED'), ('transport', 'rest')]:
            with self.subTest(field=field):
                self.assertIsNone(_audit.mcp_trace([dict(entry, **{field: bad})],
                    'deployment-agent', 'list_secrets', 'current', 'p1', 'DENIED'))
        self.assertEqual(_audit.mcp_trace([entry], 'deployment-agent', 'list_secrets',
                                        'current', 'p1', 'DENIED'), entry)


class MCPClientIntegrationTests(unittest.TestCase):
    def test_missing_decision_metadata_cannot_prove_denial(self):
        client = agent.MCPClient('http://127.0.0.1')
        with patch.object(client, '_send', return_value=({'jsonrpc': '2.0', 'id': 'x',
                'result': {'isError': True, 'content': [{'type': 'text',
                    'text': 'Permission denied opening /var/lib/cache'}]}}, None)):
            self.assertIsNotNone(client.call_tool_detailed('list_secrets')['error'])

    def test_wrong_audit_fields_cannot_prove_this_refusal(self):
        for field, value in [('request_id', 'old'), ('client_id', 'other'),
                             ('tool', 'list_deployments'), ('required_scope', 'other:read')]:
            with self.subTest(field=field), running_api() as api:
                original = api.module.APIHandler._execute_mcp_tool
                def execute(handler, name, arguments, claims, request_id):
                    result = original(handler, name, arguments, claims, request_id)
                    if name == 'list_secrets':
                        api.module.AUDIT_LOG[-1][field] = value
                    return result
                with patch.object(api.module.APIHandler, '_execute_mcp_tool', execute), \
                     patch.object(agent, 'ask_llm', return_value=('list_secrets', None)), \
                     patch.object(agent, 'get_token', return_value=('valid', None)), \
                     contextlib.redirect_stdout(io.StringIO()):
                    verdict = RunVerdict()
                    agent.scenario_scope_violation(api.url, '', '', '', 'deployment-agent', '', verdict)
                self.assertEqual(verdict.exit_code, 1)

    def test_restart_or_unreadable_audit_is_inconclusive(self):
        for mode in ('restart', 'unreadable'):
            with self.subTest(mode=mode), running_api() as api:
                original = api.module.APIHandler._execute_mcp_tool
                def execute(handler, name, arguments, claims, request_id):
                    if name == 'get_audit_log' and mode == 'restart':
                        api.module.SERVICE_INSTANCE_ID = 'new-process'
                    result = original(handler, name, arguments, claims, request_id)
                    if name == 'get_audit_log' and mode == 'unreadable':
                        result['content'][0]['text'] = 'not JSON'
                    return result
                with patch.object(api.module.APIHandler, '_execute_mcp_tool', execute), \
                     patch.object(agent, 'ask_llm', return_value=('list_secrets', None)), \
                     patch.object(agent, 'get_token', return_value=('valid', None)), \
                     contextlib.redirect_stdout(io.StringIO()):
                    verdict = RunVerdict()
                    agent.scenario_scope_violation(api.url, '', '', '', 'deployment-agent', '', verdict)
                self.assertEqual(verdict.exit_code, 2)

    def test_negotiates_calls_and_preserves_correlated_decision(self):
        with running_api() as api:
            client = agent.MCPClient(api.url, 'valid')
            info, error = client.initialize()
            self.assertIsNone(error)
            self.assertEqual(info['protocolVersion'], '2025-06-18')
            result = client.call_tool_detailed('list_secrets')
            self.assertIsNone(result['error'])
            self.assertTrue(result['is_error'])
            self.assertEqual(result['decision'], 'DENIED')
            self.assertEqual(result['request_id'], api.module.AUDIT_LOG[-1]['request_id'])
            self.assertEqual(result['instance_id'], api.module.SERVICE_INSTANCE_ID)

    def test_client_ids_do_not_collide_between_runs(self):
        a, b = agent.MCPClient('http://127.0.0.1'), agent.MCPClient('http://127.0.0.1')
        self.assertNotEqual(a._next_id(), b._next_id())

    def test_all_scenarios_with_real_http_and_controlled_inference(self):
        cases = [(False, agent.scenario_no_auth, 'list_deployments\nlist_secrets\nget_audit_log'),
                 (True, agent.scenario_with_auth, 'list_deployments\nget_audit_log'),
                 (True, agent.scenario_scope_violation, 'list_deployments\nlist_secrets')]
        for secured, scenario, output in cases:
            with self.subTest(scenario=scenario.__name__), running_api(secured) as api:
                verdict = RunVerdict()
                args = [api.url, 'http://127.0.0.1', 'test']
                if secured:
                    args += ['http://127.0.0.1', 'deployment-agent', 'test-secret']
                with patch.object(agent, 'ask_llm', return_value=(output, None)), \
                     patch.object(agent, 'get_token', return_value=('valid', None)), \
                     patch.object(agent.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
                    scenario(*args, verdict)
                self.assertEqual(verdict.exit_code, 0)
