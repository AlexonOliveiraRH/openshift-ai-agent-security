"""Verify that a converged realm does not trigger an unnecessary update."""
from pathlib import Path
import unittest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
MODULE = 'middleware_automation.keycloak.keycloak_realm'


class RealmConvergenceTests(unittest.TestCase):
    def test_probe_and_apply_share_the_same_desired_configuration(self):
        tasks = yaml.safe_load((ROOT / 'ansible/roles/keycloak_realm/tasks/main.yml').read_text())
        realm_tasks = [task for task in tasks if MODULE in task]
        self.assertEqual(len(realm_tasks), 2)
        probe, apply = realm_tasks
        self.assertIs(probe['check_mode'], True)
        self.assertIs(probe['no_log'], True)
        self.assertIs(apply['no_log'], True)
        self.assertEqual(probe[MODULE], apply[MODULE])
        condition = Environment(undefined=StrictUndefined).compile_expression(apply['when'])
        self.assertFalse(condition(**{probe['register']: {'changed': False}}))
        self.assertTrue(condition(**{probe['register']: {'changed': True}}))


if __name__ == '__main__':
    unittest.main()
