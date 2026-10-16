"""Local contract tests and controlled external-service fixtures."""
import unittest
import contextlib
import io
import sys
from unittest.mock import patch
import test_regression as helpers


class RESTEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.driver = helpers.EveryScenarioReportsItsOutcome()
        self.module = helpers.load('agent/llm_agent.py', 'rest_evidence_agent')

    def test_refused_llm_call_requires_matching_audit_record(self):
        argv = ['a', '--target', 'http://t', '--scenario', 'scope-violation'] + self.driver.KC
        self.assertEqual(self.driver.drive(self.module, argv,
                         self.driver.api_denies_without_recording()), 2)

    def test_public_audit_read_alone_does_not_demonstrate_resource_access(self):
        argv = ['a', '--target', 'http://t', '--scenario', 'no-auth']
        self.assertEqual(self.driver.drive(self.module, argv, self.driver.api_normal(),
                         llm=('check_audit', None)), 2)

    def test_authenticated_partial_success_does_not_pass(self):
        argv = ['a', '--target', 'http://t', '--scenario', 'with-auth'] + self.driver.KC
        self.assertEqual(self.driver.drive(self.module, argv, self.driver.api_normal(),
                         llm=('list_deployments list_secrets', None)), 1)

    def test_custom_realm_reaches_both_rest_token_requests(self):
        for path in ('agent/agent.py', 'agent/llm_agent.py'):
            for scenario in ('with-auth', 'scope-violation'):
                with self.subTest(path=path, scenario=scenario):
                    module = helpers.load(path, 'custom_realm_agent')
                    argv = ['a', '--target', 'http://t', '--scenario', scenario,
                            '--realm', 'custom-realm'] + self.driver.KC
                    with patch.object(sys, 'argv', argv), \
                         patch.object(module, 'get_token', return_value=(None, 'unavailable')) as token, \
                         contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(module.main(), 2)
                    self.assertEqual(token.call_args.args[1], 'custom-realm')
