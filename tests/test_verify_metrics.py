"""Regressões do contrato de identidade e baseline do verificador.

As respostas do Thanos são controladas; snapshot(), value() e main()
continuam reais. Nenhum teste acessa o cluster ou espera o scrape real.
"""
import contextlib
import importlib.util
import io
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REQUESTS = "agent_auth_requests_total"
VIOLATIONS = "agent_scope_violations_total"


def series(metric, action, count, decision=None, instance="i1"):
    labels = {"__name__": metric, "namespace": "agent-demo",
              "service_name": "target-api", "client_id": "deployment-agent",
              "action": action}
    if instance is not None:
        labels["service_instance_id"] = instance
    if decision is not None:
        labels["decision"] = decision
    return {"metric": labels, "value": [0, str(count)]}


def complete(auth=10, denied=5, violations=5, instance="i1"):
    return [
        series(REQUESTS, "GET /api/deployments", auth, "authorized", instance),
        series(REQUESTS, "GET /api/secrets", denied, "denied", instance),
        series(VIOLATIONS, "GET /api/secrets", violations, instance=instance),
    ]


class MetricsIdentityContract(unittest.TestCase):
    def run_verifier(self, snapshots, *options):
        path = ROOT / "scripts/verify_metrics.py"
        spec = importlib.util.spec_from_file_location("metrics_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        queries = 0
        clock = 0

        def query(thanos, token, promql):
            nonlocal queries
            # Duas famílias por snapshot. O seletor emitido pelo código
            # determina quais séries o substituto devolve.
            phase = min(queries // 2, len(snapshots) - 1)
            queries += 1
            metric = promql.split("{")[0]
            selectors = dict(re.findall(r'(\w+)="([^"]*)"', promql))
            return [item for item in snapshots[phase]
                    if item["metric"]["__name__"] == metric and
                    all(item["metric"].get(k) == v for k, v in selectors.items())]

        def sleep(seconds):
            nonlocal clock
            clock += seconds

        output = io.StringIO()
        with patch.object(module, "query", side_effect=query), \
             patch.object(module, "oc", return_value="example.invalid"), \
             patch.object(module, "run_agents", return_value=0), \
             patch.object(module.time, "time", side_effect=lambda: clock), \
             patch.object(module.time, "sleep", side_effect=sleep), \
             patch.object(sys, "argv", [str(path), "--wait", "45", *options]), \
             contextlib.redirect_stdout(output):
            code = module.main()
        return code, output.getvalue()

    def assert_rejected(self, snapshots):
        code, output = self.run_verifier(snapshots)
        self.assertEqual(code, 1, output)
        self.assertNotIn("PASS:", output)

    def test_partial_baseline_of_second_instance_is_not_growth(self):
        # Os 50 eventos de i2 estreiam sem baseline; não se sabe quando
        # ocorreram. A soma com i1 não pode atribuí-los à execução atual.
        self.assert_rejected([
            complete() + [series(REQUESTS, "GET /api/deployments", 100,
                                 "authorized", "i2")],
            complete() + complete(101, 50, 50, "i2"),
        ])

    def test_multiple_complete_instances_are_ambiguous_in_single_replica_lab(self):
        self.assert_rejected([
            complete() + complete(instance="i2"),
            complete(11, 6, 6) + complete(11, 6, 6, "i2"),
        ])

    def test_missing_identity_after_warmup_is_rejected(self):
        self.assert_rejected([
            [series(REQUESTS, "GET /api/deployments", 10, "authorized")],
            complete() + [series(REQUESTS, "GET /api/secrets", 20,
                                 "denied", None)],
            complete(11, 6, 6),
        ])

    def test_missing_identity_in_final_snapshot_is_rejected(self):
        self.assert_rejected([
            complete(),
            complete(11, 6, 6) + [series(REQUESTS, "GET /api/secrets", 20,
                                       "denied", None)],
        ])

    def test_missing_identity_cannot_disappear_before_final_comparison(self):
        self.assert_rejected([
            complete(),
            complete(11, 5, 5) + [series(REQUESTS, "GET /api/secrets", 20,
                                       "denied", None)],
            complete(11, 6, 6),
        ])

    def test_intermediate_instance_change_cannot_be_hidden_by_final_snapshot(self):
        self.assert_rejected([
            complete(), complete(11, 5, 5, "i2"), complete(11, 6, 6),
        ])

    def test_unique_stable_instance_with_all_deltas_passes(self):
        code, output = self.run_verifier([complete(), complete(11, 6, 6)])
        self.assertEqual(code, 0, output)
        self.assertIn("PASS:", output)

    def test_warmup_can_establish_a_complete_baseline(self):
        code, output = self.run_verifier([
            [], complete(), complete(11, 6, 6),
        ])
        self.assertEqual(code, 0, output)
        self.assertIn("PASS:", output)

    def test_stable_counters_are_not_evidence_of_traffic(self):
        self.assert_rejected([complete(), complete()])

    def test_compare_mode_never_announces_acceptance(self):
        for snapshots in ([complete(), complete()],
                          [complete() + complete(instance="i2")]):
            with self.subTest(snapshots=len(snapshots)):
                code, output = self.run_verifier(snapshots, "--compare")
                self.assertEqual(code, 0, output)
                self.assertNotIn("PASS:", output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
