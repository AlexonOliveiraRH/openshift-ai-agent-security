"""Local contract tests and controlled external-service fixtures."""
import hashlib
from pathlib import Path
import subprocess
import sys
import unittest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]


class DeploymentArtifactTests(unittest.TestCase):
    def test_stepwise_tags_retain_endpoint_initialization(self):
        play = yaml.safe_load((ROOT / 'ansible/deploy.yml').read_text())[0]
        for task in play['pre_tasks']:
            with self.subTest(task=task['name']):
                self.assertIn('always', task.get('tags', []))
        facts = [t.get('ansible.builtin.set_fact', {}) for t in play['pre_tasks']]
        self.assertTrue(any('keycloak_hostname' in fact for fact in facts))

    def test_manifest_contains_source_and_rollout_hash(self):
        source = (ROOT / 'target-api/app.py').read_text()
        documents = list(yaml.safe_load_all((ROOT / 'manifests/03-target-api.yaml').read_text()))
        config = next(d for d in documents if d and d['kind'] == 'ConfigMap')
        self.assertEqual(config['data']['app.py'].rstrip(), source.rstrip())
        digest = hashlib.sha256(source.encode()).hexdigest()
        for doc in documents:
            if doc and doc['kind'] == 'Deployment':
                self.assertEqual(doc['spec']['template']['metadata']['annotations']['checksum/app-code'], digest)

    def test_renderer_checks_without_rewriting(self):
        manifest = ROOT / 'manifests/03-target-api.yaml'
        before = manifest.read_bytes()
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/render-target-api.py'), '--check'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, manifest.read_bytes())

    def test_templates_propagate_mcp_configuration(self):
        env = Environment(undefined=StrictUndefined)
        env.filters['hash'] = lambda value, kind: hashlib.new(kind, value.encode()).hexdigest()
        env.globals['lookup'] = lambda kind, path: Path(path).read_text().rstrip('\n')
        values = dict(ns_agent_demo='agent-demo', ns_keycloak='keycloak', lab_owner_label='agent-security-demo',
            target_api_image='registry.example.com/demo:1', target_api_client_secret='test-only',
            keycloak_realm='agents', keycloak_hostname='identity.example.com',
            cluster_domain='apps.example.com', mcp_audience='custom-audience',
            mcp_resource_url='https://api.example.com/mcp', mcp_allowed_origins=['https://ui.example.com'],
            playbook_dir=str(ROOT / 'ansible'), target_api_code_hash='test-hash')
        for name in ('secured', 'unsecured'):
            source = (ROOT / f'ansible/roles/target_api/templates/target-api-{name}.yml.j2').read_text()
            docs = list(yaml.safe_load_all(env.from_string(source).render(**values)))
            pod = docs[0]['spec']['template']
            config = {v['name']: v.get('value') for v in pod['spec']['containers'][0]['env']}
            self.assertEqual(config['MCP_AUDIENCE'], 'custom-audience')
            self.assertEqual(config['MCP_ALLOWED_ORIGINS'], 'https://ui.example.com')
            self.assertEqual(pod['metadata']['annotations']['checksum/app-code'], 'test-hash')
