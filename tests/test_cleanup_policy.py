"""Local contract tests and controlled external-service fixtures."""
from pathlib import Path
import unittest
import yaml
from jinja2 import Environment, StrictUndefined
from jinja2.nativetypes import NativeEnvironment
from ansible.plugins.filter.core import FilterModule

ROOT = Path(__file__).resolve().parents[1]
OWNER = 'agent-security-demo'


class CleanupPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tasks = yaml.safe_load((ROOT / 'ansible/cleanup.yml').read_text())[0]['tasks']
        self.env = Environment(undefined=StrictUndefined)
        self.env.filters['from_yaml'] = yaml.safe_load

    def permits(self, name, **values):
        task = next(t for t in self.tasks if t['name'] == name)
        clauses = task.get('when', [])
        if isinstance(clauses, str):
            clauses = [clauses]
        return all(self.env.compile_expression(c)(lab_owner_label=OWNER, **values) for c in clauses)

    def test_helm_release_requires_every_revision_owned(self):
        name = 'Uninstall the MCP Server Helm release, if this lab installed it'
        for owned, total, allowed in [(0, 0, False), (0, 1, False), (1, 2, False), (2, 2, True)]:
            with self.subTest(owned=owned, total=total):
                self.assertEqual(self.permits(name, mcp_release_ours={'resources': [{}] * owned},
                    mcp_release_any={'resources': [{}] * total}), allowed)

    def test_shared_config_with_additional_settings_is_preserved(self):
        name = 'Remove only the shared objects this lab created'
        for owner, config, allowed in [('', {'enableUserWorkload': True}, False),
                (OWNER, {'enableUserWorkload': True}, True),
                (OWNER, {'enableUserWorkload': True, 'prometheusK8s': {'retention': '7d'}}, False)]:
            item = {'item': {'kind': 'ConfigMap'}, 'resources': [{'metadata': {'labels':
                {'app.kubernetes.io/created-by': owner}}, 'data': {'config.yaml': yaml.safe_dump(config)}}]}
            self.assertEqual(self.permits(name, item=item), allowed)

    def test_namespace_requires_ownership_complete_inspection_and_no_foreign_objects(self):
        name = 'Remove only the namespaces the lab created'
        for owner, foreign, unreadable, allowed in [('', [], [], False),
                (OWNER, ['agent-demo'], [], False), (OWNER, [], ['agent-demo'], False),
                (OWNER, [], [], True)]:
            item = {'item': 'agent-demo', 'resources': [{'metadata': {'labels':
                {'app.kubernetes.io/created-by': owner}}}]}
            self.assertEqual(self.permits(name, item=item, ns_with_foreign=foreign,
                                          ns_uninspectable=unreadable), allowed)


class ProvisioningPolicyTests(unittest.TestCase):
    def task(self, role, name):
        tasks = yaml.safe_load((ROOT / f'ansible/roles/{role}/tasks/main.yml').read_text())
        return next(t for t in tasks if t['name'] == name)

    def test_namespaces_are_labeled_only_when_absent(self):
        task = self.task('namespaces', 'Create the missing namespaces, marked as owned by the lab')
        check = Environment(undefined=StrictUndefined).compile_expression(task['when'])
        self.assertTrue(check(item={'resources': []}))
        self.assertFalse(check(item={'resources': [{'metadata': {'name': 'existing'}}]}))

    def test_preflight_refuses_foreign_objects(self):
        task = self.task('preflight', 'Collect the ones that belong to something else')
        env = Environment(undefined=StrictUndefined)
        for owner, exists, conflict in [('', False, False), ('', True, True),
                                        ('another-owner', True, True), (OWNER, True, False)]:
            item = {'resources': [{'metadata': {'labels': {'app.kubernetes.io/created-by': owner}}}]
                    if exists else []}
            result = all(env.compile_expression(c)(item=item, lab_owner_label=OWNER)
                         for c in task['when'])
            self.assertEqual(result, conflict)

    def merge(self, config):
        task = self.task('monitoring', 'Enable user workload monitoring, preserving any existing settings')
        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters.update(FilterModule().filters())
        current = env.from_string(task['vars']['cmo_current']).render(
            cmo_existing={'resources': [{'data': {'config.yaml': config}}]})
        result = env.from_string(task['kubernetes.core.k8s']['definition']['data']['config.yaml']).render(
            cmo_current=current)
        return yaml.safe_load(result) if isinstance(result, str) else result

    def test_monitoring_merge_preserves_existing_settings(self):
        for config in ['', '{}', '{prometheusK8s: {retention: 15d}}',
                       'enableUserWorkload: false\nalertmanagerMain:\n  nodeSelector:\n    role: monitoring']:
            with self.subTest(config=config):
                expected = yaml.safe_load(config) or {}
                expected['enableUserWorkload'] = True
                self.assertEqual(self.merge(config), expected)

    def test_monitoring_merge_rejects_non_mapping(self):
        with self.assertRaises(Exception):
            self.merge('- a\n- b')
