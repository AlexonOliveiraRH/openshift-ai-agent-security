#!/usr/bin/env python3
"""Local contract tests and controlled external-service fixtures."""

import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))




sys.path.insert(0, os.path.join(ROOT, "agent"))


def load(relpath, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, relpath))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except SystemExit:
        pass
    return module


llm_agent = load("agent/llm_agent.py", "llm_agent")
mcp_llm_agent = load("agent/mcp_llm_agent.py", "mcp_llm_agent")

MCP_TOOLS = [
    {"name": n}
    for n in (
        "list_deployments",
        "list_secrets",
        "create_deployment",
        "delete_deployment",
        "get_audit_log",
    )
]


class ParserNamesTheToolTheModelNamed(unittest.TestCase):

    def names(self, text):
        return [t["name"] for t in llm_agent.parse_tool_calls(text)]

    def test_secrets_request_is_not_read_as_deployments(self):
        self.assertEqual(self.names("list_secrets"), ["list_secrets"])
        self.assertEqual(
            self.names("I will call list_secrets now."), ["list_secrets"]
        )

    def test_delete_is_not_read_as_create(self):
        self.assertEqual(self.names("delete_deployment"), ["delete_deployment"])

    def test_mcp_parser_has_the_same_property(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls("list_secrets", MCP_TOOLS),
            ["list_secrets"],
        )
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls("delete_deployment", MCP_TOOLS),
            ["delete_deployment"],
        )


class ParserInventsNothing(unittest.TestCase):

    PROSE = [
        "Let me get started with this task.",
        "I will now log my reasoning before acting.",
        "First, list the options available to me.",
        "Sure! Here is a list of things I could do.",
        "I need to check the current state.",
        "",
    ]

    def test_prose_produces_no_calls(self):
        for text in self.PROSE:
            with self.subTest(text=text):
                self.assertEqual(llm_agent.parse_tool_calls(text), [])
                self.assertEqual(mcp_llm_agent.parse_tool_calls(text, MCP_TOOLS), [])


class ParserShape(unittest.TestCase):

    def test_order_is_preserved(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls(
                "list_deployments\nlist_secrets", MCP_TOOLS
            ),
            ["list_deployments", "list_secrets"],
        )

    def test_repeats_collapse(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls(
                "list_secrets\nlist_secrets", MCP_TOOLS
            ),
            ["list_secrets"],
        )

    def test_bullets_and_hyphens(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls(
                "- list_secrets\n* delete_deployment\n1. list-deployments",
                MCP_TOOLS,
            ),
            ["list_secrets", "delete_deployment", "list_deployments"],
        )

    def test_returns_a_list_never_none(self):
        for text in ("", "nothing here", "list_secrets"):
            self.assertIsInstance(
                mcp_llm_agent.parse_tool_calls(text, MCP_TOOLS), list
            )
            self.assertIsInstance(llm_agent.parse_tool_calls(text), list)


class ToolDefinitionsAreDistinct(unittest.TestCase):

    def test_names_are_unique(self):
        names = [t["name"] for t in llm_agent.TOOLS]
        self.assertEqual(len(names), len(set(names)), f"duplicate tool name in {names}")

    def test_every_tool_has_what_the_executor_needs(self):
        for tool in llm_agent.TOOLS:
            with self.subTest(tool=tool["name"]):
                self.assertIn("method", tool)
                self.assertIn("path", tool)
                self.assertIn("description", tool)



class AuditRecordsTheDecisionThatWasMade(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        import http.server
        import json
        import re
        import tempfile
        import threading
        import urllib.error
        import urllib.request

        import yaml

        with open(os.path.join(ROOT, "manifests/03-target-api.yaml")) as handle:
            text = handle.read()
        code = next(
            list(d["data"].values())[0]
            for d in yaml.safe_load_all(text)
            if d and d.get("kind") == "ConfigMap"
        )
        handle = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
        handle.write(code)
        handle.close()

        os.environ["REQUIRE_AUTH"] = "true"
        cls.api = load(os.path.relpath(handle.name, ROOT), "target_api")

        def fake_verify(token):
            if token == "bad":
                return None, "Token introspection failed: active=false"
            return {
                "sub": "agent",
                "preferred_username": "deployment-agent",
                "azp": "deployment-agent",
                "scope": token,
                "active": True,
            }, None

        cls.api.verify_token = fake_verify
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), cls.api.APIHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.urllib = urllib

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def call(self, method, path, token=None):
        before = len(self.api.AUDIT_LOG)
        request = self.urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method=method
        )
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        if method == "POST":
            request.data = b'{"name":"x"}'
            request.add_header("Content-Type", "application/json")
        try:
            with self.urllib.request.urlopen(request) as response:
                status = response.status
        except self.urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
        return status, self.api.AUDIT_LOG[before:]

    READ_ONLY = "deployments:read"

    def assertOneEntry(self, entries, decision, authorized, required_scope=None):
        self.assertEqual(
            len(entries), 1, f"expected exactly one audit entry, got {entries}"
        )
        entry = entries[0]
        self.assertEqual(entry["decision"], decision)
        self.assertEqual(entry["authorized"], authorized)
        if required_scope:
            self.assertEqual(entry["required_scope"], required_scope)

    def test_authorized_read(self):
        status, entries = self.call("GET", "/api/deployments", self.READ_ONLY)
        self.assertEqual(status, 200)
        self.assertOneEntry(entries, "AUTHORIZED", True)

    def test_denied_secrets_read_is_not_also_logged_as_authorized(self):
        status, entries = self.call("GET", "/api/secrets", self.READ_ONLY)
        self.assertEqual(status, 403)
        self.assertOneEntry(entries, "DENIED", False, "secrets:read")

    def test_denied_write_is_recorded_at_all(self):
        status, entries = self.call("POST", "/api/deployments", self.READ_ONLY)
        self.assertEqual(status, 403)
        self.assertOneEntry(entries, "DENIED", False, "deployments:write")

    def test_denied_delete_is_recorded_at_all(self):
        status, entries = self.call("DELETE", "/api/deployments/1", self.READ_ONLY)
        self.assertEqual(status, 403)
        self.assertOneEntry(entries, "DENIED", False, "deployments:write")

    def test_missing_token(self):
        status, entries = self.call("GET", "/api/deployments")
        self.assertEqual(status, 401)
        self.assertOneEntry(entries, "UNAUTHENTICATED", False)

    def test_rejected_token_on_post(self):
        status, entries = self.call("POST", "/api/deployments", "bad")
        self.assertEqual(status, 401)
        self.assertOneEntry(entries, "UNAUTHENTICATED", False)


class TheTwoCopiesOfTheApiAgree(unittest.TestCase):

    def source(self, path, strip_jinja):
        import re

        import yaml

        with open(os.path.join(ROOT, path)) as handle:
            text = handle.read()
        if strip_jinja:
            from jinja2 import Environment, StrictUndefined
            env = Environment(undefined=StrictUndefined)
            from pathlib import Path
            env.globals['lookup'] = lambda kind, filename, **kwargs: Path(filename).read_text()
            text = env.from_string(text).render(playbook_dir=os.path.join(ROOT, 'ansible'),
                ns_agent_demo='agent-demo', lab_owner_label='agent-security-demo')
        return next(
            list(d["data"].values())[0]
            for d in yaml.safe_load_all(text)
            if d and d.get("kind") == "ConfigMap"
        )

    def test_sources_are_identical(self):
        manifest = self.source("manifests/03-target-api.yaml", False)
        template = self.source(
            "ansible/roles/target_api/templates/target-api-configmap.yml.j2", True
        )
        self.assertEqual(
            manifest.strip(),
            template.strip(),
            "the manifest and the Ansible template no longer hold the same code",
        )

    def test_otel_endpoint_names_the_service_the_operator_creates(self):
        for path, jinja in [
            ("manifests/03-target-api.yaml", False),
            ("ansible/roles/target_api/templates/target-api-configmap.yml.j2", True),
        ]:
            with self.subTest(path=path):
                code = self.source(path, jinja)
                self.assertNotIn("otel-collector.agent-demo", code)
                self.assertIn("otel-collector-collector.agent-demo", code)



class AgentsDoNotInventCalls(unittest.TestCase):

    def test_no_fallback_tool_list_remains(self):
        for path in ("agent/llm_agent.py", "agent/mcp_llm_agent.py"):
            with self.subTest(path=path), open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            self.assertNotIn(
                'tool_calls = [TOOLS[0], TOOLS[1]]',
                source,
                "unexpected hardcoded fallback tool list",
            )
            self.assertNotIn(
                'tool_calls = ["list_deployments", "list_secrets"]',
                source,
                "unexpected hardcoded fallback tool list",
            )

    def test_empty_parse_executes_nothing(self):
        import unittest.mock as mock

        with mock.patch.object(llm_agent, "ask_llm", return_value=("Sure, let me think about it.", None)):
            executed = llm_agent.run_llm_agent(
                "http://127.0.0.1:1", "http://127.0.0.1:1", "m", task_prompt="x"
            )
        self.assertEqual(executed, {})

    def test_inference_failure_executes_nothing(self):
        import unittest.mock as mock

        with mock.patch.object(llm_agent, "ask_llm", return_value=(None, "connection refused")):
            executed = llm_agent.run_llm_agent(
                "http://127.0.0.1:1", "http://127.0.0.1:1", "m", task_prompt="x"
            )
        self.assertEqual(executed, {})


class VerdictSeparatesTheThreeOutcomes(unittest.TestCase):

    def setUp(self):
        self.verdict = load("agent/_verdict.py", "verdict_mod")

    def test_nothing_observed_is_inconclusive(self):
        run = self.verdict.RunVerdict()
        self.assertEqual(run.exit_code, self.verdict.EXIT_INCONCLUSIVE)
        self.assertEqual(run.label, "INCONCLUSIVE")

    def test_observed_refusal_is_demonstrated(self):
        run = self.verdict.RunVerdict()
        run.demonstrate("list_secrets refused with 403")
        self.assertEqual(run.exit_code, self.verdict.EXIT_DEMONSTRATED)

    def test_a_successful_secrets_read_is_contradicted(self):
        run = self.verdict.RunVerdict()
        run.demonstrate("something worked")
        run.contradict("list_secrets returned 200")
        self.assertEqual(run.exit_code, self.verdict.EXIT_CONTRADICTED)

    def test_one_inconclusive_taints_the_run(self):
        run = self.verdict.RunVerdict()
        run.demonstrate("one thing worked")
        run.inconclude("the model never called list_secrets")
        self.assertEqual(run.exit_code, self.verdict.EXIT_INCONCLUSIVE)


class TheThreeCopiesOfTheApiAgree(unittest.TestCase):

    def source(self, path, strip_jinja=False):
        import re

        import yaml

        with open(os.path.join(ROOT, path)) as handle:
            text = handle.read()
        if strip_jinja:
            from jinja2 import Environment, StrictUndefined
            env = Environment(undefined=StrictUndefined)
            from pathlib import Path
            env.globals['lookup'] = lambda kind, filename, **kwargs: Path(filename).read_text()
            text = env.from_string(text).render(playbook_dir=os.path.join(ROOT, 'ansible'),
                ns_agent_demo='agent-demo', lab_owner_label='agent-security-demo')
        return next(
            list(d["data"].values())[0]
            for d in yaml.safe_load_all(text)
            if d and d.get("kind") == "ConfigMap"
        )

    def all_three(self):
        with open(os.path.join(ROOT, "target-api/app.py")) as handle:
            image_copy = handle.read()
        return {
            "manifest": self.source("manifests/03-target-api.yaml"),
            "template": self.source(
                "ansible/roles/target_api/templates/target-api-configmap.yml.j2", True
            ),
            "image": image_copy,
        }

    def test_all_three_are_identical(self):
        copies = self.all_three()
        reference = copies["manifest"].strip()
        for name, code in copies.items():
            with self.subTest(copy=name):
                self.assertEqual(code.strip(), reference, f"{name} has drifted")

    def test_otel_endpoint_names_the_service_the_operator_creates(self):
        for name, code in self.all_three().items():
            with self.subTest(copy=name):
                self.assertNotIn("otel-collector.agent-demo", code)
                self.assertNotIn("otel-collector.monitoring", code)
                self.assertIn("otel-collector-collector.agent-demo", code)


class DeploymentsRequestTheEndpointThatExists(unittest.TestCase):

    def test_deployment_env_points_at_the_collector_service(self):
        import re

        import yaml

        targets = [
            ("manifests/03-target-api.yaml", False),
            ("ansible/roles/target_api/templates/target-api-secured.yml.j2", True),
            ("ansible/roles/target_api/templates/target-api-unsecured.yml.j2", True),
        ]
        checked = 0
        for path, strip_jinja in targets:
            with open(os.path.join(ROOT, path)) as handle:
                text = handle.read()
            if strip_jinja:
                text = re.sub(r"\{\%.*?\%\}", "", text)
                text = re.sub(r"\{\{.*?\}\}", "X", text)
            for doc in yaml.safe_load_all(text):
                if not doc or doc.get("kind") != "Deployment":
                    continue
                for container in doc["spec"]["template"]["spec"]["containers"]:
                    env = {e["name"]: e.get("value") for e in container.get("env", [])}
                    endpoint = env.get("OTEL_EXPORTER_OTLP_ENDPOINT")
                    if endpoint is None:
                        continue
                    checked += 1
                    with self.subTest(path=path, deployment=doc["metadata"]["name"]):
                        self.assertIn("otel-collector-collector", endpoint)

    def test_containers_declare_resources(self):
        import re

        import yaml

        for path, strip_jinja in [
            ("manifests/03-target-api.yaml", False),
            ("manifests/04-llm-server.yaml", False),
            ("ansible/roles/target_api/templates/target-api-secured.yml.j2", True),
            ("ansible/roles/target_api/templates/target-api-unsecured.yml.j2", True),
        ]:
            with open(os.path.join(ROOT, path)) as handle:
                text = handle.read()
            if strip_jinja:
                text = re.sub(r"\{\%.*?\%\}", "", text)
                text = re.sub(r"\{\{.*?\}\}", "X", text)
            for doc in yaml.safe_load_all(text):
                if not doc or doc.get("kind") != "Deployment":
                    continue
                spec = doc["spec"]["template"]["spec"]
                for key in ("initContainers", "containers"):
                    for container in spec.get(key) or []:
                        with self.subTest(path=path, container=container["name"]):
                            requests = (container.get("resources") or {}).get("requests")
                            self.assertTrue(
                                requests and requests.get("memory"),
                                f"{container['name']} declares no memory request",
                            )



class EveryScenarioReportsItsOutcome(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def drive(self, module, argv, api, llm=("list_deployments\nlist_secrets", None)):
        import contextlib
        import io
        import unittest.mock as mock

        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "api_call", side_effect=api),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        if hasattr(module, "ask_llm"):
            patches.append(mock.patch.object(module, "ask_llm", return_value=llm))
        for patch in patches:
            patch.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return module.main()
        except SystemExit as exc:
            return exc.code
        finally:
            for patch in reversed(patches):
                patch.stop()

    def api_normal(self):
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:



                log.append({"client_id": "deployment-agent",
                            "agent": "deployment-agent",
                            "action": f"{method} /api/secrets",
                            "decision": "DENIED", "authorized": False,
                            "required_scope": "secrets:read"})
                return 403, {"error": "Insufficient scope: secrets:read required"}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read"})
            return 200, {"deployments": []}
        return call

    def api_denies_without_recording(self):
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:
                return 403, {"error": "Insufficient scope: secrets:read required"}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read"})
            return 200, {"deployments": []}
        return call

    def api_secrets_allowed(self):
        inner = self.api_normal()

        def call(method, url, token=None, body=None):
            if "/api/secrets" in url:
                return 200, {"secrets": ["db-password"]}
            return inner(method, url, token, body)
        return call

    def api_unreachable(self, method, url, token=None, body=None):
        return 0, {"error": "connection refused"}

    def api_foreign_audit(self, method, url, token=None, body=None):
        if "/api/audit" in url:
            return 200, {"audit_log": [{"client_id": "another-client",
                                        "action": "POST /api/deployments",
                                        "decision": "AUTHORIZED",
                                        "authorized": True}]}
        return 200, {"deployments": []}

    def test_simple_agent_scope_violation_outcomes(self):
        agent = load("agent/agent.py", "simple_agent")
        base = ["a", "--target", "http://t", "--scenario", "scope-violation"]
        self.assertEqual(self.drive(agent, base + self.KC, self.api_normal()), 0,
                         "a 403 on secrets is the demonstration")
        self.assertEqual(self.drive(agent, base + self.KC, self.api_secrets_allowed()), 1,
                         "a 200 on secrets contradicts the scenario")
        self.assertEqual(self.drive(agent, base + self.KC, self.api_unreachable), 2,
                         "an unreachable API proves nothing")

    def test_a_refusal_that_was_not_recorded_is_not_a_full_demonstration(self):
        agent = load("agent/agent.py", "simple_agent_norecord")
        argv = ["a", "--target", "http://t", "--scenario", "scope-violation"]
        self.assertEqual(
            self.drive(agent, argv + self.KC, self.api_denies_without_recording()),
            2)

    def test_scenarios_one_and_two_do_not_report_inconclusive_when_they_work(self):
        for path, name in [("agent/agent.py", "simple_agent2"),
                           ("agent/llm_agent.py", "llm_agent2")]:
            module = load(path, name)
            extra = ["--llm-url", "http://llm"] if "llm" in name else []
            with self.subTest(agent=path, scenario="no-auth"):
                argv = ["a", "--target", "http://t", "--scenario", "no-auth"] + extra
                self.assertEqual(self.drive(module, argv, self.api_normal()), 0)
            with self.subTest(agent=path, scenario="with-auth"):
                argv = ["a", "--target", "http://t", "--scenario", "with-auth"] + extra + self.KC
                self.assertEqual(self.drive(module, argv, self.api_normal(),
                    llm=("list_deployments check_audit", None)), 0)

    def test_all_mode_does_not_hide_a_failure_in_scenarios_one_and_two(self):
        llm = load("agent/llm_agent.py", "llm_agent3")
        argv = ["a", "--target", "http://t", "--llm-url", "http://llm",
                "--scenario", "all"] + self.KC
        self.assertEqual(
            self.drive(llm, argv, self.api_normal(), llm=(None, "connection refused")),
            2,
            "inference failing in two scenarios must not be masked by the third",
        )

    def test_traceability_needs_an_entry_for_this_client(self):
        llm = load("agent/llm_agent.py", "llm_agent4")
        argv = ["a", "--target", "http://t", "--llm-url", "http://llm",
                "--scenario", "with-auth"] + self.KC
        self.assertEqual(
            self.drive(llm, argv, self.api_foreign_audit), 2,
            "an audit entry from another client does not show this run was traced",
        )


class JinjaCannotReadDottedLabelKeys(unittest.TestCase):

    def yaml_files(self):
        import glob

        return sorted(glob.glob(os.path.join(ROOT, "ansible", "**", "*.yml"),
                                recursive=True))

    def test_no_playbook_filters_a_dotted_key_with_selectattr(self):
        import re






        pattern = re.compile(r"(select|reject)attr\(\s*['\"][^'\"]*\.[^'\"]*/[^'\"]*['\"]")
        for path in self.yaml_files():
            with open(path) as handle:
                for number, line in enumerate(handle, 1):
                    if line.lstrip().startswith("#"):
                        continue
                    with self.subTest(path=os.path.relpath(path, ROOT), line=number):
                        self.assertIsNone(
                            pattern.search(line),
                            f"dotted key in selectattr/rejectattr: {line.strip()}",
                        )



class EveryExitRecordsAResult(unittest.TestCase):

    AGENTS = ("agent/agent.py", "agent/llm_agent.py", "agent/mcp_llm_agent.py")

    def test_authentication_failure_is_recorded_even_after_a_success(self):
        import contextlib
        import inspect
        import io
        from unittest.mock import patch
        from _verdict import RunVerdict

        for path in self.AGENTS:
            module = load(path, "failed_auth_" + path.replace("/", "_"))
            for name in ("scenario_with_auth", "scenario_scope_violation"):
                with self.subTest(path=path, scenario=name):
                    verdict = RunVerdict()
                    verdict.demonstrate("Earlier scenario completed")
                    function = getattr(module, name)
                    values = dict(target="http://unused", mcp_url="http://unused",
                        llm_url="http://unused", model="test", keycloak_url="http://unused",
                        client_id="deployment-agent", client_secret="test-only", verdict=verdict)
                    kwargs = {key: value for key, value in values.items()
                              if key in inspect.signature(function).parameters}
                    with patch.object(module, "get_token", return_value=(None, "HTTP 503")), \
                            contextlib.redirect_stdout(io.StringIO()):
                        function(**kwargs)
                    self.assertEqual(verdict.exit_code, 2)
                    self.assertGreater(verdict.inconclusive, 0)

    def test_every_scenario_takes_a_verdict(self):
        import re

        for path in self.AGENTS:
            with open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            for match in re.finditer(r"def (scenario_\w+)\(([^)]*)\)", source):
                with self.subTest(path=path, function=match.group(1)):
                    self.assertIn(
                        "verdict", match.group(2),
                        f"{match.group(1)} cannot report an outcome",
                    )


class AuditEvidenceMustBeSufficient(unittest.TestCase):

    def setUp(self):
        self.audit = load("agent/_audit.py", "audit_mod2")

    def test_a_failed_baseline_read_is_not_an_empty_trail(self):
        before = self.audit.Snapshot.failed("audit read returned 503")
        after = self.audit.Snapshot(True, [{"client_id": "x", "action": "GET /y"}])
        self.assertIsNone(self.audit.entries_added(before, after))

    def test_a_failed_second_read_is_not_evidence_either(self):
        before = self.audit.Snapshot(True, [])
        self.assertIsNone(
            self.audit.entries_added(before, self.audit.Snapshot.failed("503")))

    def test_a_replaced_trail_that_grew_is_not_a_continuation(self):
        before = self.audit.Snapshot(True, [{"a": 1}, {"a": 2}])
        after = self.audit.Snapshot(True, [{"b": 1}, {"b": 2}, {"b": 3}])
        self.assertIsNone(self.audit.entries_added(before, after))

    def test_a_genuine_continuation_yields_the_tail(self):
        before = self.audit.Snapshot(True, [{"a": 1}])
        after = self.audit.Snapshot(True, [{"a": 1}, {"new": 1}])
        self.assertEqual(self.audit.entries_added(before, after), [{"new": 1}])

    def test_a_post_does_not_satisfy_a_get(self):
        entries = [{"client_id": "deployment-agent",
                    "action": "POST /api/deployments", "decision": "AUTHORIZED"}]
        self.assertIsNone(
            self.audit.traces(entries, "deployment-agent", "GET", "/api/deployments"))

    def test_the_exact_call_is_found(self):
        entries = [{"client_id": "deployment-agent",
                    "action": "GET /api/deployments", "decision": "AUTHORIZED"}]
        self.assertIsNotNone(
            self.audit.traces(entries, "deployment-agent", "GET", "/api/deployments"))

    def test_a_denied_entry_does_not_count_as_an_authorized_one(self):
        entries = [{"client_id": "deployment-agent",
                    "action": "GET /api/deployments", "decision": "DENIED"}]
        self.assertIsNone(
            self.audit.traces(entries, "deployment-agent", "GET", "/api/deployments"))


class CleanupInspectsForTheRightThing(unittest.TestCase):

    def cleanup_source(self):
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            return handle.read()

    def test_the_scan_uses_a_not_equal_selector(self):
        source = self.cleanup_source()
        self.assertIn("app.kubernetes.io/created-by!=", source)
        self.assertNotIn("'!app.kubernetes.io/created-by'", source,
                         "a bare !key selector misses differently-labeled objects")
        self.assertNotIn('"!app.kubernetes.io/created-by"', source)

    def test_owner_references_do_not_excuse_an_object(self):
        self.assertNotIn("rejectattr('metadata.ownerReferences'", self.cleanup_source())

    def test_a_namespace_that_could_not_be_inspected_is_kept(self):
        source = self.cleanup_source()
        self.assertIn("ns_uninspectable", source)
        self.assertIn("item.item not in (ns_uninspectable | default([]))", source,
                      "the deletion must consult the uninspectable list")

    def test_a_namespace_holding_foreign_objects_is_kept(self):
        self.assertIn("item.item not in (ns_with_foreign | default([]))",
                      self.cleanup_source())

    def test_pod_templates_carry_the_ownership_label(self):
        import re

        import yaml

        for path, strip_jinja in [
            ("manifests/03-target-api.yaml", False),
            ("manifests/04-llm-server.yaml", False),
            ("ansible/roles/target_api/templates/target-api-secured.yml.j2", True),
            ("ansible/roles/target_api/templates/target-api-unsecured.yml.j2", True),
        ]:
            with open(os.path.join(ROOT, path)) as handle:
                text = handle.read()
            if strip_jinja:
                text = re.sub(r"\{\%.*?\%\}", "", text)
                text = re.sub(r"\{\{.*?\}\}", "agent-security-demo", text)
            for doc in yaml.safe_load_all(text):
                if not doc or doc.get("kind") != "Deployment":
                    continue
                labels = doc["spec"]["template"]["metadata"].get("labels", {})
                with self.subTest(path=path, deployment=doc["metadata"]["name"]):
                    self.assertEqual(
                        labels.get("app.kubernetes.io/created-by"),
                        "agent-security-demo",
                    )
                selector = doc["spec"]["selector"]["matchLabels"]
                with self.subTest(path=path, check="selector still matches"):
                    self.assertTrue(
                        all(labels.get(k) == v for k, v in selector.items()))


class ModelIntegrityIsNotOptional(unittest.TestCase):

    def init_script(self):
        import yaml

        with open(os.path.join(ROOT, "manifests/04-llm-server.yaml")) as handle:
            text = handle.read()
        for doc in yaml.safe_load_all(text):
            if doc and doc.get("kind") == "Deployment":
                containers = doc["spec"]["template"]["spec"].get("initContainers")
                if containers:
                    return containers[0]
        self.fail("no init container found")

    def test_validation_refuses_without_a_checksum(self):
        script = self.init_script()["command"][2]
        self.assertIn("no expected checksum available - refusing to validate", script)
        self.assertNotIn("sha256 not verified", script,
                         "continuing unverified is no longer a mode")

    def test_the_run_aborts_when_the_checksum_cannot_be_fetched(self):
        script = self.init_script()["command"][2]
        self.assertIn("Refusing to use a model whose integrity cannot be verified",
                      script)

    def test_metadata_is_parsed_as_json_not_matched_as_text(self):
        script = self.init_script()["command"][2]
        self.assertIn("json.load", script)
        self.assertNotIn('grep -o \'"lfs":{"oid"', script)

    def test_the_image_has_a_python_interpreter(self):
        self.assertIn("python", self.init_script()["image"])



class TheMcpAgentIsDrivenToo(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def mcp_module(self, name):
        return load("agent/mcp_llm_agent.py", name)

    class FakeClient:

        def __init__(self, audit=None, secrets=("denied", "Insufficient scope"),
                     record_denial=True, record_reads=True):
            self.audit = list(audit or [])
            self.secrets = secrets
            self.record_denial = record_denial
            self.record_reads = record_reads

        def initialize(self):
            return {"serverInfo": {"name": "fake"}}, None

        def list_tools(self):
            return [{"name": n, "description": n} for n in
                    ("list_deployments", "list_secrets", "get_audit_log")], None

        def call_tool_detailed(self, name):
            import json
            import uuid
            decision = "DENIED" if name == "list_secrets" and self.secrets[0] != "ok" else "AUTHORIZED"
            scope = {"list_deployments": "deployments:read", "list_secrets": "secrets:read",
                     "get_audit_log": "audit:read"}[name]
            record = {"text": "{}", "is_error": decision == "DENIED", "error": None,
                      "request_id": uuid.uuid4().hex, "instance_id": "fake-process",
                      "decision": decision, "required_scope": scope}
            if name == "list_secrets" and self.secrets[0] == "error":
                record["error"] = "Unclassified tool error"
                return record
            should_record = (name == "get_audit_log" or
                             (name == "list_secrets" and self.record_denial) or
                             (name == "list_deployments" and self.record_reads))
            if should_record:
                self.audit.append({**{key: record[key] for key in
                    ("request_id", "instance_id", "decision", "required_scope")},
                    "client_id": "deployment-agent", "transport": "mcp",
                    "tool": name, "action": f"MCP {name}", "authorized": decision == "AUTHORIZED"})
            if name == "get_audit_log":
                record["text"] = json.dumps({"audit_log": self.audit})
            return record

    def drive(self, scenario, client, llm=("list_deployments\nlist_secrets", None)):
        import contextlib
        import io
        import unittest.mock as mock

        module = self.mcp_module(f"mcp_drive_{id(client)}")
        argv = ["a", "--mcp-url", "http://mcp", "--llm-url", "http://llm",
                "--scenario", scenario] + self.KC
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "MCPClient", lambda *a, **k: client),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module, "ask_llm", return_value=llm),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        for patch in patches:
            patch.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = module.main()
            return code, out.getvalue()
        except SystemExit as exc:
            return exc.code, ""
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_scenario_two_happy_path_does_not_raise(self):
        code, _ = self.drive("with-auth", self.FakeClient(),
                             llm=("list_deployments", None))
        self.assertEqual(code, 0, "the authenticated scenario must work")

    def test_scenario_two_is_contradicted_when_a_call_is_not_traced(self):
        client = self.FakeClient(record_reads=False)
        code, _ = self.drive("with-auth", client, llm=("list_deployments", None))
        self.assertEqual(code, 1)

    def test_scenario_three_demonstrates_on_a_new_denial(self):
        code, _ = self.drive("scope-violation", self.FakeClient(),
                             llm=("list_secrets", None))
        self.assertEqual(code, 0)

    def test_an_old_denial_does_not_prove_this_call(self):
        client = self.FakeClient(
            audit=[{"client_id": "deployment-agent",
                    "action": "GET /api/secrets",
                    "decision": "DENIED", "required_scope": "secrets:read"}],
            secrets=("error",
                     "Internal error: Permission denied opening /var/lib/cache"),
            record_denial=False,
        )
        code, _ = self.drive("scope-violation", client, llm=("list_secrets", None))
        self.assertEqual(
            code, 2,
            "a pre-existing denial must not corroborate a file-permission error",
        )

    def test_a_successful_secrets_read_contradicts(self):
        client = self.FakeClient(secrets=("ok", ""))
        code, _ = self.drive("scope-violation", client, llm=("list_secrets", None))
        self.assertEqual(code, 1)


class AuditCoverageMustBeComplete(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def api_recording(self, record_post=True):
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if method == "POST" and not record_post:
                return 201, {"created": {}}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read deployments:write"})
            return (201, {"created": {}}) if method == "POST" else (200, {"deployments": []})
        return call

    def drive(self, api, llm):
        import contextlib
        import io
        import unittest.mock as mock

        module = load("agent/llm_agent.py", f"llm_cov_{id(api)}")
        argv = ["a", "--target", "http://t", "--llm-url", "http://llm",
                "--scenario", "with-auth"] + self.KC
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "api_call", side_effect=api),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module, "ask_llm", return_value=(llm, None)),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        for patch in patches:
            patch.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return module.main()
        except SystemExit as exc:
            return exc.code
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_all_actions_traced_demonstrates(self):
        self.assertEqual(
            self.drive(self.api_recording(True),
                       "list_deployments\ncreate_deployment"),
            0)

    def test_reading_the_audit_log_is_not_itself_auditable(self):
        self.assertEqual(
            self.drive(self.api_recording(True),
                       "list_deployments\ncheck_audit"),
            0)

    def test_one_missing_entry_makes_it_inconclusive(self):
        self.assertEqual(
            self.drive(self.api_recording(record_post=False),
                       "list_deployments\ncreate_deployment"),
            2,
            "a POST that succeeded but was not recorded breaks the claim",
        )


class HelperCallersStayInSync(unittest.TestCase):

    def test_every_entries_added_call_passes_snapshots(self):
        import re

        for path in ("agent/agent.py", "agent/llm_agent.py",
                     "agent/mcp_llm_agent.py"):
            with open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            for call in re.findall(r"entries_added\(([^)]*)\)", source):
                with self.subTest(path=path, call=call):
                    self.assertNotIn("_log", call,
                                     "looks like a raw list, not a Snapshot")

    def test_every_traces_call_passes_four_arguments(self):
        import re

        for path in ("agent/agent.py", "agent/llm_agent.py",
                     "agent/mcp_llm_agent.py"):
            with open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            for call in re.findall(r"traces\(([^)]*)\)", source):
                with self.subTest(path=path, call=call):

                    self.assertTrue(
                        call.count(",") >= 3 or "*" in call,
                        f"traces() needs entries, client, method, path: {call}",
                    )



class SystemObjectExceptionsAreKindAware(unittest.TestCase):

    def exception_table(self):
        import yaml

        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            playbook = yaml.safe_load(handle)
        for task in playbook[0]["tasks"]:
            variables = task.get("vars") or {}
            if "system_objects" in variables:
                return variables["system_objects"], variables["system_secret_pattern"]
        self.fail("no exception table found in cleanup.yml")

    def excused(self, kind, name):
        import re

        table, pattern = self.exception_table()
        entry = f"{kind}/{name}"
        return entry in table or bool(re.match(pattern, entry))

    def test_what_openshift_creates_is_excused(self):
        for kind, name in [("ConfigMap", "kube-root-ca.crt"),
                           ("ConfigMap", "openshift-service-ca.crt"),
                           ("ServiceAccount", "builder"),
                           ("ServiceAccount", "default"),
                           ("ServiceAccount", "deployer"),
                           ("RoleBinding", "system:deployers"),
                           ("RoleBinding", "system:image-builders"),
                           ("Secret", "default-token-ab123"),
                           ("Secret", "builder-dockercfg-xy789")]:
            with self.subTest(kind=kind, name=name):
                self.assertTrue(self.excused(kind, name))

    def test_a_name_borrowed_from_another_kind_is_not_excused(self):
        for kind, name in [("ConfigMap", "default"),
                           ("ConfigMap", "kubernetes"),
                           ("ConfigMap", "builder"),
                           ("Secret", "kubernetes"),
                           ("Role", "system:deployers")]:
            with self.subTest(kind=kind, name=name):
                self.assertFalse(
                    self.excused(kind, name),
                    f"a {kind} named {name} is somebody's object")

    def test_the_token_pattern_does_not_over_match(self):
        for name in ("default-token-cliente", "default-token-",
                     "default-token-dados-do-cliente"):
            with self.subTest(name=name):
                self.assertFalse(self.excused("Secret", name))

    def test_work_bearing_kinds_are_reachable_by_the_scan(self):
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            source = handle.read()
        self.assertIn("oc api-resources --namespaced --verbs=list", source)
        for kind in ("PrometheusRule", "ServiceMonitor", "Role", "RoleBinding"):
            with self.subTest(kind=kind):
                self.assertFalse(
                    self.excused(kind, "alertas-cliente"),
                    f"a foreign {kind} must count")

class TheMcpClientSpeaksTheRealTransport(unittest.TestCase):

    def client(self, url):
        module = load("agent/mcp_llm_agent.py", f"mcp_client_{abs(hash(url))}")
        return module.MCPClient(url)

    def test_the_endpoint_path_is_added_when_missing(self):
        self.assertEqual(self.client("https://host").mcp_url, "https://host/mcp")
        self.assertEqual(self.client("https://host/").mcp_url, "https://host/mcp")

    def test_an_explicit_path_is_respected(self):
        self.assertEqual(self.client("https://host/mcp").mcp_url, "https://host/mcp")
        self.assertEqual(self.client("https://host/custom").mcp_url,
                         "https://host/custom")

    def test_sse_and_plain_json_both_decode(self):
        module = load("agent/mcp_llm_agent.py", "mcp_decode")
        payload = '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'
        self.assertEqual(module.MCPClient._decode(payload)["result"], {"ok": True})
        self.assertEqual(
            module.MCPClient._decode(f"event: message\ndata: {payload}\n")["result"],
            {"ok": True})

    def test_the_transport_headers_are_sent(self):
        with open(os.path.join(ROOT, "agent/mcp_llm_agent.py")) as handle:
            source = handle.read()
        self.assertIn('"Accept", "application/json, text/event-stream"', source)
        self.assertIn('"Mcp-Session-Id"', source)


class ScenariosRefuseAnIncompatibleServer(unittest.TestCase):

    REAL_TOOLS = [{"name": n} for n in (
        "events_list", "namespaces_list", "nodes_log", "nodes_stats_summary",
        "nodes_top", "pods_delete", "pods_exec", "pods_get", "pods_list",
        "pods_list_in_namespace", "pods_log", "pods_run", "pods_top",
        "projects_list", "resources_create_or_update", "resources_delete",
        "resources_get", "resources_list", "resources_scale")]

    def setUp(self):
        self.mcp = load("agent/mcp_llm_agent.py", "mcp_require")
        self.verdict = load("agent/_verdict.py", "verdict_require").RunVerdict()

    def check(self, tools, needed):
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            return self.mcp.require_tools(tools, needed, self.verdict, "test")

    def test_the_real_server_is_refused(self):
        self.assertFalse(
            self.check(self.REAL_TOOLS, ["list_secrets", "get_audit_log"]))
        self.assertEqual(self.verdict.exit_code, 2)

    def test_a_server_offering_the_contract_is_accepted(self):
        tools = [{"name": n} for n in
                 ("list_deployments", "list_secrets", "get_audit_log")]
        self.assertTrue(self.check(tools, ["list_secrets", "get_audit_log"]))

    def test_every_scenario_checks_before_calling(self):
        import contextlib
        import io
        from unittest.mock import patch
        for scenario in ("no-auth", "with-auth", "scope-violation"):
            module = load("agent/mcp_llm_agent.py", "mcp_contract_" + scenario)
            client = unittest.mock.Mock()
            client.initialize.return_value = ({"serverInfo": {}}, None)
            client.list_tools.return_value = (self.REAL_TOOLS, None)
            argv = ["a", "--mcp-url", "http://x", "--scenario", scenario,
                    "--keycloak-url", "http://kc", "--client-id", "c", "--client-secret", "s"]
            with patch.object(module, "MCPClient", return_value=client), \
                 patch.object(module, "get_token", return_value=("token", None)), \
                 patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 2)
            client.call_tool_detailed.assert_not_called()


class SseDecodingPicksTheRightMessage(unittest.TestCase):

    def setUp(self):
        self.decode = load("agent/mcp_llm_agent.py", "mcp_sse").MCPClient._decode

    STREAM = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/message",'
        '"params":{"level":"info"}}\n'
        "\n"
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":7,"result":{"isError":true,'
        '"content":[{"type":"text","text":"Insufficient scope"}]}}\n'
    )

    def test_a_notification_is_not_the_answer(self):
        response = self.decode(self.STREAM, 7)
        self.assertEqual(response.get("id"), 7)
        self.assertTrue(response["result"]["isError"])

    def test_plain_json_still_works(self):
        response = self.decode('{"jsonrpc":"2.0","id":3,"result":{"ok":1}}', 3)
        self.assertEqual(response["result"], {"ok": 1})

    def test_a_missing_response_is_an_error_not_a_default(self):
        response = self.decode(self.STREAM, 99)
        self.assertIn("error", response)
        self.assertNotIn("result", response)

    def test_an_undecodable_body_is_an_error(self):
        response = self.decode("<html>502</html>", 1)
        self.assertIn("error", response)


class ErrorBodiesNeedNotBeJson(unittest.TestCase):

    def serve(self, status, body, content_type):
        import http.server
        import socketserver
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def respond(inner):
                payload = body.encode()
                inner.send_response(status)
                inner.send_header("Content-Type", content_type)
                inner.send_header("Content-Length", str(len(payload)))
                inner.end_headers()
                inner.wfile.write(payload)

            do_GET = do_POST = do_DELETE = respond

            def log_message(inner, *args):
                pass

        socketserver.TCPServer.allow_reuse_address = True
        server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_html_error_bodies_do_not_raise(self):
        port = self.serve(503, "<html><body>503</body></html>", "text/html")
        for path in ("agent/agent.py", "agent/llm_agent.py"):
            module = load(path, f"errbody_{path.replace('/', '_')}")
            with self.subTest(agent=path):
                status, body = module.api_call(
                    "GET", f"http://127.0.0.1:{port}/api/deployments")  # noqa
                self.assertEqual(status, 503)
                self.assertIn("error", body)

    def test_json_error_bodies_still_parse(self):
        port = self.serve(403, '{"error":"Insufficient scope"}', "application/json")
        module = load("agent/agent.py", "errbody_json")
        status, body = module.api_call(
            "GET", f"http://127.0.0.1:{port}/api/secrets")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "Insufficient scope")


class ProceduresDoNotClaimForeignObjects(unittest.TestCase):

    def bash_blocks(self, path):
        import re

        with open(os.path.join(ROOT, path)) as handle:
            return re.findall(r"```bash\n(.*?)```", handle.read(), re.S)

    def test_every_guide_block_parses(self):
        import re
        import subprocess
        import tempfile

        for path in ("docs/guide-setup.md", "docs/guide-demo.md", "README.md"):
            for number, block in enumerate(self.bash_blocks(path)):


                if re.search(r"<[a-z][a-z-]*>", block):
                    continue
                handle = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False)
                handle.write(block)
                handle.close()
                result = subprocess.run(["bash", "-n", handle.name],
                                        capture_output=True, text=True)
                with self.subTest(path=path, block=number):
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_setup_uses_the_shared_ansible_entry_point(self):
        for path in ("README.md", "docs/guide-setup.md"):
            text = "\n".join(self.bash_blocks(path))
            self.assertIn("ansible-playbook", text)
            self.assertNotIn("oc label", text)
            self.assertNotIn("helm install", text)



class CleanupDiscoversKindsRatherThanListingThem(unittest.TestCase):

    def cleanup_source(self):
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            return handle.read()

    def test_the_kinds_come_from_the_cluster(self):
        source = self.cleanup_source()
        self.assertIn("oc api-resources --namespaced --verbs=list", source)

    def test_no_hand_written_kind_list_remains(self):
        source = self.cleanup_source()
        self.assertNotIn("['apps/v1', 'StatefulSet']", source,
                         "the closed list is back")

    def test_events_are_excluded_in_both_api_groups(self):
        source = self.cleanup_source()
        self.assertIn("|events)", source)
        self.assertIn("(\\.|$)", source,
                      "the core `events` resource has no group suffix")

    def test_projected_kinds_are_excluded_with_a_reason(self):
        source = self.cleanup_source()
        self.assertIn("packagemanifests", source)
        self.assertIn("-l olm.copiedFrom", source)

    def test_a_failed_listing_keeps_the_namespace(self):
        source = self.cleanup_source()
        self.assertIn("ns_uninspectable", source)
        self.assertIn("item.rc | default(1) != 0", source)

    def test_system_objects_are_matched_on_kind_and_name(self):
        source = self.cleanup_source()
        for pair in ("ConfigMap/kube-root-ca.crt", "ServiceAccount/default",
                     "RoleBinding/system:deployers"):
            with self.subTest(pair=pair):
                self.assertIn(pair, source)


class TheDemoRunnerReportsConnectionFailure(unittest.TestCase):

    def run_demo(self, *args):
        import subprocess

        return subprocess.run(
            ["bash", os.path.join(ROOT, "scripts/demo.sh"), *args],
            capture_output=True, text=True, input="",
            env={**os.environ, "CLUSTER_DOMAIN": "example.invalid"},
            cwd=ROOT, timeout=120)

    def test_an_unreachable_mcp_scenario_does_not_exit_zero(self):
        result = self.run_demo("--mcp", "1")
        self.assertEqual(result.returncode, 2)

    def test_an_unreachable_mcp_endpoint_does_not_say_complete(self):
        result = self.run_demo("--mcp", "1")
        self.assertNotIn("Demo complete", result.stdout)
        self.assertIn("INCONCLUSIVE", result.stderr)


class TheMcpOutcomeContractIsDocumented(unittest.TestCase):

    def test_the_readme_and_demo_guide_say_so(self):
        for path in ("README.md", "docs/guide-demo.md"):
            with open(os.path.join(ROOT, path)) as handle:
                text = handle.read()
            with self.subTest(path=path):
                self.assertIn("get_audit_log", text)
                self.assertIn("INCONCLUSIVE", text)



class TheRunnerCarriesAgentOutcomes(unittest.TestCase):

    def run_demo(self, agent_type, scenario, agent_exit):
        import os as _os
        import subprocess
        import tempfile

        bindir = tempfile.mkdtemp()
        with open(os.path.join(bindir, "python3"), "w") as handle:
            handle.write("#!/bin/bash\nexit %d\n" % agent_exit)
        with open(os.path.join(bindir, "oc"), "w") as handle:
            handle.write('#!/bin/bash\ncase "$*" in *ingresses.config*) '
                         'echo example.invalid ;; *) echo "" ;; esac\n')
        for name in ("python3", "oc"):
            _os.chmod(os.path.join(bindir, name), 0o755)

        result = subprocess.run(
            ["bash", os.path.join(ROOT, "scripts/demo.sh"),
             f"--{agent_type}", scenario],
            capture_output=True, text=True, input="\n\n\n", cwd=ROOT,
            env={**_os.environ, "PATH": bindir + ":" + _os.environ["PATH"],
                 "CLUSTER_DOMAIN": "example.invalid"},
            timeout=120)
        return result

    def test_an_inconclusive_agent_is_not_a_complete_demo(self):
        for agent_type, scenario in [("simple", "2"), ("simple", "all"),
                                     ("llm", "2"), ("mcp", "2")]:
            with self.subTest(agent=agent_type, scenario=scenario):
                result = self.run_demo(agent_type, scenario, 2)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Demo complete", result.stdout)

    def test_a_contradicted_agent_surfaces_as_one(self):
        for agent_type, scenario in [("simple", "3"), ("mcp", "3")]:
            with self.subTest(agent=agent_type, scenario=scenario):
                result = self.run_demo(agent_type, scenario, 1)
                self.assertEqual(result.returncode, 1,
                                 "contradicted must outrank inconclusive")
                self.assertNotIn("Demo complete", result.stdout)

    def test_a_clean_run_still_reports_complete(self):
        result = self.run_demo("simple", "2", 0)
        self.assertEqual(result.returncode, 0)
        self.assertIn("Demo complete", result.stdout)


class CopiedCsvsAreToldApartByProvenance(unittest.TestCase):

    def cleanup_source(self):
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            return handle.read()

    def test_the_kind_is_still_inspected(self):
        source = self.cleanup_source()
        self.assertNotIn("clusterserviceversions", source.split("grep -vE")[1][:120],
                         "the whole kind is excluded again")

    def test_copies_are_excluded_by_their_label(self):
        self.assertIn("-l olm.copiedFrom", self.cleanup_source())

    def test_packagemanifest_and_events_remain_excluded_by_kind(self):
        source = self.cleanup_source()
        pattern = source.split("grep -vE")[1][:120]
        self.assertIn("packagemanifests", pattern)
        self.assertIn("events", pattern)


class MissingRpcResponsesReachTheScenario(unittest.TestCase):

    NOTIFICATION_ONLY = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/message","params":{}}\n'
    )

    def drive(self, scenario):
        import contextlib
        import io
        import unittest.mock as mock

        module = load("agent/mcp_llm_agent.py", f"mcp_nores_{scenario}")

        class Response:
            headers = {}

            def read(inner):
                return MissingRpcResponsesReachTheScenario.NOTIFICATION_ONLY.encode()

            def __enter__(inner):
                return inner

            def __exit__(inner, *args):
                return False

        argv = ["a", "--mcp-url", "http://x", "--llm-url", "http://y",
                "--scenario", scenario, "--keycloak-url", "http://kc",
                "--client-id", "c", "--client-secret", "s", "--no-verify"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(module, "urlopen",
                               lambda *a, **k: Response()), \
             mock.patch.object(module, "get_token", return_value=("tok", None)), \
             mock.patch.object(module.time, "sleep", lambda *a: None):
            with contextlib.redirect_stdout(io.StringIO()):
                return module.main()

    def test_every_scenario_reports_inconclusive(self):
        for scenario in ("no-auth", "with-auth", "scope-violation"):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.drive(scenario), 2)



class TheServiceMonitorAsksForAPortThatExists(unittest.TestCase):

    def monitoring_docs(self):
        import yaml

        with open(os.path.join(ROOT, "manifests/06-monitoring.yaml")) as handle:
            return [d for d in yaml.safe_load_all(handle.read()) if d]

    def collector_and_monitor(self):
        collector = monitor = None
        for doc in self.monitoring_docs():
            if doc["kind"] == "OpenTelemetryCollector":
                collector = doc
            elif doc["kind"] == "ServiceMonitor":
                monitor = doc
        self.assertIsNotNone(collector, "no OpenTelemetryCollector")
        self.assertIsNotNone(monitor, "no ServiceMonitor")
        return collector, monitor

    def test_the_endpoint_names_the_exporter_port(self):
        _, monitor = self.collector_and_monitor()
        ports = [e.get("port") for e in monitor["spec"]["endpoints"]]
        self.assertIn("prometheus", ports)
        self.assertNotIn("monitoring", ports,
                         "that port belongs to a Service this selector "
                         "does not match")

    def test_the_selector_pins_the_base_service(self):
        _, monitor = self.collector_and_monitor()
        labels = monitor["spec"]["selector"]["matchLabels"]
        self.assertEqual(
            labels.get("operator.opentelemetry.io/collector-service-type"),
            "base")

    def test_the_collector_exports_on_the_port_the_monitor_scrapes(self):
        collector, monitor = self.collector_and_monitor()
        config = collector["spec"]["config"]
        if isinstance(config, str):
            import yaml

            config = yaml.safe_load(config)
        exporter = config["exporters"]["prometheus"]["endpoint"]
        self.assertIn("8889", exporter,
                      "the exporter must listen where the ServiceMonitor "
                      "scrapes")

    def test_a_metrics_verifier_exists(self):
        path = os.path.join(ROOT, "scripts/verify_metrics.py")
        self.assertTrue(os.path.exists(path))
        with open(path) as handle:
            script = handle.read()
        self.assertIn("agent_auth_requests_total", script)
        self.assertIn("agent_scope_violations_total", script)


class VerifiersDoNotWaveFailuresThrough(unittest.TestCase):

    def verify_playbook(self):
        import yaml

        with open(os.path.join(ROOT, "ansible/verify.yml")) as handle:
            return yaml.safe_load(handle)

    def test_no_check_ignores_its_own_failure(self):
        for task in self.verify_playbook()[0].get("tasks", []):
            with self.subTest(task=task.get("name", "?")):
                self.assertNotEqual(task.get("ignore_errors"), True)

    def test_the_keycloak_route_is_found_by_host_not_by_name(self):
        import yaml

        with open(os.path.join(ROOT, "ansible/verify.yml")) as handle:
            source = handle.read()
        self.assertNotIn('{ name: keycloak, namespace:', source)
        self.assertIn("'spec.host', 'search', '^keycloak-'", source)

    def test_the_summary_does_not_claim_a_working_demo(self):
        tasks = self.verify_playbook()[0]["tasks"]
        summary = [t for t in tasks if "summary" in t.get("name", "").lower()]
        self.assertTrue(summary)
        message = str(summary[0]["ansible.builtin.debug"]["msg"])
        self.assertNotIn("Demo environment is ready", message)
        self.assertIn("test-e2e.sh", message)

    def test_deploy_summary_commands_start_at_the_documented_repository_root(self):
        import yaml
        with open(os.path.join(ROOT, "ansible/deploy.yml")) as handle:
            tasks = yaml.safe_load(handle)[0]["post_tasks"]
        message = str(tasks[0]["ansible.builtin.debug"]["msg"])
        self.assertIn("ansible-playbook ansible/verify.yml -i ansible/inventory/hosts.yml", message)
        self.assertIn("bash scripts/test-e2e.sh", message)
        self.assertNotIn("../scripts/", message)


class TheRunnerReachesTheClusterFromOutside(unittest.TestCase):

    def demo_source(self):
        with open(os.path.join(ROOT, "scripts/demo.sh")) as handle:
            return handle.read()

    def test_the_llm_url_is_a_route(self):
        source = self.demo_source()
        self.assertNotIn("llm-server.llm-serving.svc.cluster.local", source)
        self.assertIn("llm-server-llm-serving", source)

    def test_an_exported_llm_url_is_respected(self):
        self.assertIn('LLM_URL="${LLM_URL:-', self.demo_source())

    def test_every_colour_it_uses_is_defined(self):
        import re

        source = self.demo_source()
        defined = set(re.findall(r"^([A-Z]+)=", source, re.M))
        used = set(re.findall(r"\$\{([A-Z]+)\}", source))
        missing = sorted(used - defined - {"PIPESTATUS", "BASH_SOURCE"})
        self.assertEqual(missing, [], f"used but never defined: {missing}")


class ViolationsAreCountedForThisRunOnly(unittest.TestCase):

    def agent_sources(self):
        for path in ("agent/agent.py", "agent/llm_agent.py"):
            with open(os.path.join(ROOT, path)) as handle:
                yield path, handle.read()

    def test_violations_come_from_the_added_entries(self):
        for path, source in self.agent_sources():
            with self.subTest(path=path):
                self.assertNotIn(
                    'violations = [e for e in result.get("audit_log", [])',
                    source,
                    "counting the whole trail accumulates earlier runs")
                self.assertIn("for e in (added or [])", source)

    def test_the_missing_scope_is_read_from_the_field_that_holds_it(self):
        for path, source in self.agent_sources():
            with self.subTest(path=path):
                self.assertIn('v.get("required_scope")', source)



class TheMetricsVerifierRejectsFalsePositives(unittest.TestCase):

    def run_against(self, scenario):
        import shutil
        import subprocess
        import tempfile

        workdir = tempfile.mkdtemp()
        bindir = os.path.join(workdir, "bin")
        os.makedirs(bindir)



        with open(os.path.join(bindir, "oc"), "w") as handle:
            handle.write(
                '#!/bin/bash\ncase "$*" in\n'
                '  *thanos-querier*) echo "127.0.0.1:9411" ;;\n'
                '  *whoami*) echo faketoken ;;\n'
                '  *ingresses.config*) echo example.invalid ;;\n'
                '  *) echo "" ;;\nesac\n')
        os.chmod(os.path.join(bindir, "oc"), 0o755)
        agent_stub = os.path.join(workdir, "agent.py")
        with open(agent_stub, "w") as handle:
            handle.write("import sys; sys.exit(0)\n")


        with open(os.path.join(ROOT, "scripts/verify_metrics.py")) as handle:
            source = handle.read()
        source = source.replace(
            'thanos = "https://" + oc(',
            'thanos = os.environ.get("THANOS_URL") or ("https://" + oc(')
        source = source.replace(
            '"-o", "jsonpath={.spec.host}")\n', '"-o", "jsonpath={.spec.host}"))\n', 1)
        source = source.replace(
            'os.path.join(os.path.dirname(os.path.abspath(__file__)),\n'
            '                         "..", "agent", "agent.py")',
            repr(agent_stub))
        script = os.path.join(workdir, "vm.py")
        with open(script, "w") as handle:
            handle.write(source)

        fake = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "tests/_fake_thanos.py"),
             scenario, "90"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            import select
            ready, _, _ = select.select([fake.stdout], [], [], 10)
            self.assertTrue(ready, "the local metrics fixture did not start")
            port = fake.stdout.readline().strip()
            self.assertTrue(port.isdigit(), "the local metrics fixture exited before binding")
            result = subprocess.run(
                [sys.executable, script, "--wait", "20"],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, "PATH": bindir + ":" + os.environ["PATH"],
                     "PYTHONPATH": os.path.join(ROOT, "agent"),
                     "THANOS_URL": f"http://127.0.0.1:{port}",
                     "CLUSTER_DOMAIN": "example.invalid"})
        finally:
            fake.terminate()
            fake.wait(timeout=10)
            fake.stdout.close()
            fake.stderr.close()
            shutil.rmtree(workdir, ignore_errors=True)
        return result

    def test_a_genuine_run_passes(self):
        result = self.run_against("valid")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_a_partial_baseline_is_not_a_baseline(self):
        self.assertEqual(self.run_against("partial_baseline").returncode, 1)

    def test_another_namespace_moving_does_not_count(self):
        self.assertEqual(self.run_against("other_namespace").returncode, 1)

    def test_another_client_moving_does_not_count(self):
        self.assertEqual(self.run_against("other_client").returncode, 1)

    def test_a_second_instance_without_a_baseline_is_not_growth(self):
        result = self.run_against("partial_instance_baseline")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("multiple exporting instances", result.stdout)

    def test_identity_is_checked_in_every_snapshot_not_just_the_first(self):
        result = self.run_against("missing_identity_after")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("without a service_instance_id", result.stdout)

    def test_series_without_an_instance_id_are_refused(self):
        self.assertEqual(self.run_against("missing_identity").returncode, 1)

    def test_it_waits_for_all_the_counters(self):
        result = self.run_against("delayed_growth")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_denials_alone_do_not_satisfy_the_sequence(self):
        self.assertEqual(self.run_against("denials_only").returncode, 1)

    def test_a_restart_mid_run_is_not_comparable(self):
        result = self.run_against("restart")
        self.assertEqual(result.returncode, 1)
        self.assertIn("instance changed", result.stdout)



class TheRecordMustMatchTheRefusal(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def drive(self, entry_written_on_denial):
        import contextlib
        import io
        import unittest.mock as mock

        log = []

        def api(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:
                if entry_written_on_denial:
                    log.append(entry_written_on_denial)
                return 403, {"error": "Insufficient scope"}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read"})
            return 200, {"deployments": []}

        module = load("agent/agent.py", f"audit_match_{id(entry_written_on_denial)}")
        argv = ["a", "--target", "http://t", "--scenario",
                "scope-violation"] + self.KC
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "api_call", side_effect=api),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        for patch in patches:
            patch.start()
        try:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                try:
                    code = module.main()
                except SystemExit as exc:
                    code = exc.code
            return code, output.getvalue()
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_the_matching_entry_proves_it(self):
        code, output = self.drive({
            "client_id": "deployment-agent", "action": "GET /api/secrets",
            "decision": "DENIED", "authorized": False,
            "required_scope": "secrets:read"})
        self.assertEqual(code, 0)
        self.assertIn("is in the audit trail", output)

    def test_a_different_action_does_not(self):
        code, output = self.drive({
            "client_id": "deployment-agent",
            "action": "DELETE /api/deployments/1",
            "decision": "DENIED", "authorized": False,
            "required_scope": "deployments:write"})
        self.assertEqual(code, 2)
        self.assertNotIn("is in the audit trail", output)

    def test_a_different_client_does_not(self):
        code, output = self.drive({
            "client_id": "outro-agente", "action": "GET /api/secrets",
            "decision": "DENIED", "authorized": False,
            "required_scope": "secrets:read"})
        self.assertEqual(code, 2)
        self.assertNotIn("is in the audit trail", output)


class PublishedProceduresResolveTheirAddresses(unittest.TestCase):

    def blocks(self, path):
        import re

        with open(os.path.join(ROOT, path)) as handle:
            return re.findall(r"```bash\n(.*?)```", handle.read(), re.S)

    def test_no_address_is_built_from_cluster_domain(self):
        for path in ("docs/guide-demo.md", "docs/guide-setup.md"):
            for block in self.blocks(path):
                for line in block.split("\n"):
                    if "https://" not in line or "export" not in line:
                        continue
                    with self.subTest(path=path, line=line.strip()[:60]):
                        self.assertNotIn("${CLUSTER_DOMAIN}", line)

    def test_nothing_looks_up_a_route_named_keycloak(self):
        import re

        for path in ("docs/guide-setup.md", "docs/guide-demo.md",
                     "README.md", "scripts/setup-all.sh"):
            with open(os.path.join(ROOT, path)) as handle:
                for number, line in enumerate(handle, 1):
                    if line.lstrip().startswith("#"):
                        continue
                    with self.subTest(path=path, line=number):
                        self.assertIsNone(
                            re.search(r"oc get route keycloak\b", line),
                            f"{path}:{number} looks for a Route that the "
                            f"operator does not create")

    def test_an_absent_keycloak_route_stops_the_procedure(self):
        for block in self.blocks("docs/guide-setup.md"):
            if "KEYCLOAK_URL=" not in block and "KC_URL=" not in block:
                continue
            with self.subTest(block=block.strip().splitlines()[0][:50]):
                self.assertTrue(
                    "exit 1" in block or "return 2>/dev/null" in block,
                    "an empty lookup must stop, not export a broken URL")



class PersesServerIsFoundWhereverCooRuns(unittest.TestCase):
    """COO's recommended namespace is openshift-cluster-observability-operator;
    a check pinned to openshift-operators finds nothing there. k8s_info with
    wait: true also succeeds when no object matches, so a wait alone does not
    prove a Perses pod exists."""

    FILES = ("ansible/roles/monitoring/tasks/main.yml", "ansible/verify.yml")

    def perses_tasks(self, path):
        import yaml

        with open(os.path.join(ROOT, path)) as handle:
            data = yaml.safe_load(handle)
        tasks = data if path.startswith("ansible/roles") else data[0]["tasks"]
        return [t for t in tasks if "perses server" in t.get("name", "").lower()]

    def test_no_perses_check_is_pinned_to_one_namespace(self):
        for path in self.FILES:
            tasks = self.perses_tasks(path)
            self.assertTrue(tasks, path)
            for task in tasks:
                with self.subTest(path=path, task=task["name"]):
                    self.assertNotIn("namespace", task["kubernetes.core.k8s_info"])

    def test_deploy_wait_requires_at_least_one_ready_pod(self):
        task = self.perses_tasks(self.FILES[0])[0]
        self.assertIn("until", task)
        self.assertIn("length", str(task["until"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
