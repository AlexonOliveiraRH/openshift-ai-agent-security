"""Local contract tests and controlled external-service fixtures."""
import contextlib
import importlib.util
import io
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def series(transport, count, instance='p1', namespace='agent-demo', client='deployment-agent'):
    actions = ('GET /api/deployments', 'GET /api/secrets') if transport == 'rest' else (
        'MCP list_deployments', 'MCP list_secrets')
    result = []
    for metric, decision, action in [('agent_auth_requests_total', 'authorized', actions[0]),
                                    ('agent_auth_requests_total', 'denied', actions[1]),
                                    ('agent_scope_violations_total', None, actions[1])]:
        labels = dict(__name__=metric, transport=transport, action=action, namespace=namespace,
                      client_id=client, service_name='target-api')
        if instance:
            labels['service_instance_id'] = instance
        if decision:
            labels['decision'] = decision
        result.append({'metric': labels, 'value': [0, str(count)]})
    return result


class TransportMetricsTests(unittest.TestCase):
    def run_verifier(self, snapshots, transport='all'):
        spec = importlib.util.spec_from_file_location('transport_metrics', ROOT / 'scripts/verify_metrics.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        queries = clock = 0
        def query(thanos, token, promql):
            nonlocal queries
            phase = min(queries // (4 if transport == 'all' else 2), len(snapshots)-1)
            queries += 1
            selectors = dict(re.findall(r'(\w+)="([^"]*)"', promql))
            return [row for row in snapshots[phase] if row['metric']['__name__'] == promql.split('{')[0]
                    and all(row['metric'].get(key) == value for key, value in selectors.items())]
        def sleep(seconds):
            nonlocal clock
            clock += seconds
        with patch.object(module, 'query', side_effect=query), patch.object(module, 'oc', return_value='example.invalid'), \
             patch.object(module, 'run_agents', return_value=0), patch.object(module.time, 'sleep', side_effect=sleep), \
             patch.object(module.time, 'time', side_effect=lambda: clock), \
             patch.object(sys, 'argv', ['verify_metrics.py', '--transport', transport, '--wait', '45']), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            code = module.main()
        return code, output.getvalue()

    def test_rest_growth_does_not_validate_stationary_mcp(self):
        code, output = self.run_verifier([series('rest', 10)+series('mcp', 10),
                                         series('rest', 11)+series('mcp', 10)])
        self.assertEqual(code, 1, output)

    def test_both_transports_must_advance(self):
        code, output = self.run_verifier([series('rest', 10)+series('mcp', 10),
                                         series('rest', 11)+series('mcp', 11)])
        self.assertEqual(code, 0, output)

    def test_missing_identity_in_both_snapshots_is_not_a_stable_baseline(self):
        code, output = self.run_verifier([series('mcp', 10, None),
                                         series('mcp', 11, None)], 'mcp')
        self.assertEqual(code, 1, output)
        self.assertIn('without a service_instance_id', output)

    def test_wrong_transport_with_identical_action_cannot_satisfy_query(self):
        baseline, after = series('mcp', 10), series('mcp', 10)
        wrong = series('mcp', 11)
        for row in wrong:
            row['metric']['transport'] = 'rest'
        code, output = self.run_verifier([baseline, after+wrong], 'mcp')
        self.assertEqual(code, 1, output)

    def test_other_transport_instance_is_outside_selected_measurement(self):
        foreign = series('mcp', 10, 'other-process')
        for row in foreign:
            row['metric']['transport'] = 'rest'
        code, output = self.run_verifier([series('mcp', 10)+foreign,
                                         series('mcp', 11)+foreign], 'mcp')
        self.assertEqual(code, 0, output)

    def test_missing_identity_restart_and_foreign_series_are_rejected(self):
        for changed in [series('mcp', 11, None), series('mcp', 11, 'p2'),
                        series('mcp', 10)+series('mcp', 11, namespace='foreign'),
                        series('mcp', 10)+series('mcp', 11, client='foreign')]:
            code, output = self.run_verifier([series('mcp', 10), changed], 'mcp')
            self.assertEqual(code, 1, output)
