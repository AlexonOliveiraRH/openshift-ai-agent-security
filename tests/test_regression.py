#!/usr/bin/env python3
"""Regression tests for the agent-side logic.

Needs PyYAML, to read the manifests the tests assert against. Nothing else
beyond the standard library, and no cluster.

    python3 tests/test_regression.py

Every test here exists because something was wrong. The comment above each
group says what, so that a future change that reintroduces it fails with a
message explaining why the behaviour matters rather than just "assert
failed".

These run without a cluster: they exercise parsing, classification and the
Target API handler in-process - not the deployment.
"""

import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The agents import _verdict as a sibling module, which works when they run
# as scripts (their own directory leads sys.path). Importing them from here
# needs the same thing made explicit.
sys.path.insert(0, os.path.join(ROOT, "agent"))


def load(relpath, name):
    """Import a module from the agent directory without running its CLI."""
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
    """The parser used substring matching, which got the tool wrong.

    `list` is a substring of both list_deployments and list_secrets, so the
    first one checked always won: a model asking for list_secrets was
    recorded as calling list_deployments. The scope-violation scenario - the
    one the talk builds to - was therefore reading deployments and being
    authorised, while the slide said a secrets read had been denied.
    delete_deployment resolved to create_deployment the same way.
    """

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
    """Prose containing a tool name's word fragments produced a tool call.

    "First, list the options" yielded list_deployments. The demo then showed
    an action the model never asked for, while the narration claimed the LLM
    had decided to take it.
    """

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
    """Ordering, de-duplication and the list-marker formats models emit."""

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
        """A bare `return` once produced None and the caller did `for x in`.

        All three MCP scenarios died with TypeError: 'NoneType' object is
        not iterable.
        """
        for text in ("", "nothing here", "list_secrets"):
            self.assertIsInstance(
                mcp_llm_agent.parse_tool_calls(text, MCP_TOOLS), list
            )
            self.assertIsInstance(llm_agent.parse_tool_calls(text), list)


class ToolDefinitionsAreDistinct(unittest.TestCase):
    """Two tools sharing a name would make any parser ambiguous."""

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
    """The audit log contradicted the response it was supposed to explain.

    _authenticate wrote `"authorized": True` as soon as the token verified -
    before any scope check had run. A request then refused with 403 was
    already on record as authorized, and only the secrets path appended a
    second, contradicting entry. A denied POST or DELETE added nothing, so
    the log said "authorized" and stopped there. A 401 on POST or DELETE
    was never recorded at all.

    This is the trail the talk presents as the traceability evidence, so
    the test drives the real handler out of the manifest and asserts one
    entry per request carrying the decision that was actually returned.
    """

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
        """Send one request and return (status, the audit entries it added)."""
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
    """The Target API source lives twice: in the manifest and in the Ansible
    template. They had already drifted - the manifest pointed the OTel
    exporter at `otel-collector.agent-demo`, a Service that does not exist,
    while the template used the `-collector` suffix the operator actually
    creates. Anyone following README.md exported metrics nowhere and saw an
    empty dashboard.
    """

    def source(self, path, strip_jinja):
        import re

        import yaml

        with open(os.path.join(ROOT, path)) as handle:
            text = handle.read()
        if strip_jinja:
            text = re.sub(r"\{\%\s*(raw|endraw)\s*\%\}\n?", "", text)
            text = re.sub(r"\{\{.*?\}\}", "X", text)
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
    """When the parser found nothing, the executor substituted a guess.

    Both agents fell back to [list_deployments, list_secrets] and then
    printed "LLM decided to call 2 tool(s)" - the code's choice, reported
    as the model's. Tightening the parser made this fire *more* often,
    because a strict parser returns [] where the loose one invented a
    match. A run where the model named no tool demonstrates nothing and
    has to say so.
    """

    def test_no_fallback_tool_list_remains(self):
        for path in ("agent/llm_agent.py", "agent/mcp_llm_agent.py"):
            with self.subTest(path=path), open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            self.assertNotIn(
                'tool_calls = [TOOLS[0], TOOLS[1]]',
                source,
                "the fabrication fallback is back",
            )
            self.assertNotIn(
                'tool_calls = ["list_deployments", "list_secrets"]',
                source,
                "the fabrication fallback is back",
            )

    def test_empty_parse_executes_nothing(self):
        """run_*_agent returns an empty mapping rather than running a guess."""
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
    """A run that proved nothing must not exit like a run that proved it.

    The scope-violation scenario printed "RHBK's scope enforcement blocked
    it" on every run - including runs where the model never called
    list_secrets, where inference failed, and where the call errored in
    transport. All of them exited 0.
    """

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
    """The Target API source exists three times.

    manifests/03-target-api.yaml holds it in a ConfigMap, the Ansible role
    renders the same ConfigMap from a template, and target-api/app.py is
    what the Containerfile bakes into the image. The ConfigMap is mounted
    over the image's copy at runtime, so app.py drifted unnoticed - it
    still carried the audit defects and an OTel endpoint
    (otel-collector.monitoring.svc) pointing at a namespace this lab does
    not even create.
    """

    def source(self, path, strip_jinja=False):
        import re

        import yaml

        with open(os.path.join(ROOT, path)) as handle:
            text = handle.read()
        if strip_jinja:
            text = re.sub(r"\{\%\s*(raw|endraw)\s*\%\}\n?", "", text)
            text = re.sub(r"\{\{.*?\}\}", "X", text)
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
    """The env var overrides the default, so fixing the default is not enough.

    The embedded code's fallback endpoint was corrected while both
    Deployments kept setting OTEL_EXPORTER_OTLP_ENDPOINT to the Service
    that does not exist. The manual path exported metrics nowhere and the
    dashboard stayed empty.
    """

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
        """No requests means BestEffort - evicted first under memory pressure."""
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
    """The verdict reached only scenario 3, and only in two of the agents.

    Consequences reproduced before the fix: a perfectly good run of
    scenarios 1 and 2 exited 2 (which `demo.sh`, running under `set -e`,
    treated as a failure); a run of `--scenario all` where inference died
    in scenarios 1 and 2 still exited 0 because scenario 3 happened to
    work; and the simple agent asserted BLOCKED whether the secrets read
    returned 403, returned 200, or never connected.
    """

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def drive(self, module, argv, api, llm=("list_deployments\nlist_secrets", None)):
        """Run a real main() with only the external calls substituted."""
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
        """Secured API: deployments allowed, secrets refused, audit records it."""
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:
                # The real API records the refusal; a fake that does not
                # makes the scenario look like one where the block
                # happened but was never logged.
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
        """Refuses the secrets read but writes nothing to the trail."""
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
        """Audit holds only an entry from a different client."""
        if "/api/audit" in url:
            return 200, {"audit_log": [{"client_id": "outro-cliente",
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
        """A 403 establishes the refusal. It says nothing about whether
        the refusal was written down - and the scenario claims both.
        The block is still reported; the run is not called a success."""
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
                self.assertEqual(self.drive(module, argv, self.api_normal()), 0)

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
    """selectattr('app.kubernetes.io/created-by', ...) matches nothing.

    Jinja reads the dots as attribute navigation, so the literal label key
    is never found. Written into the ownership guards, it made deploy
    refuse its own Helm release on a second run and made cleanup never
    uninstall it. The playbooks now let the API server apply the label
    filter via label_selectors, which cannot go wrong this way.
    """

    def yaml_files(self):
        import glob

        return sorted(glob.glob(os.path.join(ROOT, "ansible", "**", "*.yml"),
                                recursive=True))

    def test_no_playbook_filters_a_dotted_key_with_selectattr(self):
        import re

        # Only literal label and annotation keys. A dotted path such as
        # spec.nodeName or metadata.labels.app is navigation, which is
        # exactly what selectattr is for and works correctly. A key
        # carrying a "/" is never a path - it is a label key, and Jinja
        # will not find it.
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
    """A scenario that returned early recorded nothing.

    In `--scenario all`, scenario 1 succeeding and scenarios 2 and 3 both
    dying on a 503 from the token endpoint produced "Run verdict:
    DEMONSTRATED", exit 0 - two failures invisible because neither path
    reached a verdict call.

    This reads the source rather than driving every failure, because the
    exits are many and the property is structural: no return inside a
    scenario may be reached without a verdict having been recorded.
    """

    AGENTS = ("agent/agent.py", "agent/llm_agent.py", "agent/mcp_llm_agent.py")

    def test_no_scenario_returns_without_recording(self):
        import re

        for path in self.AGENTS:
            with open(os.path.join(ROOT, path)) as handle:
                lines = handle.read().split("\n")
            function = None
            for number, line in enumerate(lines):
                opened = re.match(r"def (scenario_\w+)\(", line)
                if opened:
                    function = opened.group(1)
                    guarded = False
                elif re.match(r"def \w+\(", line):
                    function = None
                if function is None:
                    continue
                # Either the scenario records directly, or it hands the
                # verdict to a helper that records on its behalf
                # (require_tools does this, since it owns the message).
                # Either the scenario records directly, or it hands the
                # verdict to a helper that records on its behalf
                # (require_tools does, since it owns the message). The
                # function's own signature does not count - it mentions
                # `verdict` without recording anything, and counting it
                # made this test pass over a genuinely silent return.
                if not line.lstrip().startswith("def ") and (
                    "verdict." in line
                    or re.search(r"\w+\([^)]*\bverdict\b", line)
                ):
                    guarded = True
                if re.match(r"\s+return\s*$", line):
                    with self.subTest(path=path, function=function, line=number + 1):
                        self.assertTrue(
                            guarded,
                            f"{function} returns at line {number + 1} without "
                            f"having recorded a verdict",
                        )
                    guarded = False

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
    """Three ways the audit check accepted something it should not have."""

    def setUp(self):
        self.audit = load("agent/_audit.py", "audit_mod2")

    def test_a_failed_baseline_read_is_not_an_empty_trail(self):
        """A 503 on the first read used to become an empty baseline, after
        which an entry from an earlier run looked new."""
        before = self.audit.Snapshot.failed("audit read returned 503")
        after = self.audit.Snapshot(True, [{"client_id": "x", "action": "GET /y"}])
        self.assertIsNone(self.audit.entries_added(before, after))

    def test_a_failed_second_read_is_not_evidence_either(self):
        before = self.audit.Snapshot(True, [])
        self.assertIsNone(
            self.audit.entries_added(before, self.audit.Snapshot.failed("503")))

    def test_a_replaced_trail_that_grew_is_not_a_continuation(self):
        """Detecting a restart only when the trail shrank missed the case
        where it was replaced and had already grown past the baseline."""
        before = self.audit.Snapshot(True, [{"a": 1}, {"a": 2}])
        after = self.audit.Snapshot(True, [{"b": 1}, {"b": 2}, {"b": 3}])
        self.assertIsNone(self.audit.entries_added(before, after))

    def test_a_genuine_continuation_yields_the_tail(self):
        before = self.audit.Snapshot(True, [{"a": 1}])
        after = self.audit.Snapshot(True, [{"a": 1}, {"new": 1}])
        self.assertEqual(self.audit.entries_added(before, after), [{"new": 1}])

    def test_a_post_does_not_satisfy_a_get(self):
        """Matching the path alone let a recorded POST stand in for a GET
        that was never recorded."""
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


class McpTextIsAHintNotProof(unittest.TestCase):
    """"Permission denied opening /var/lib/cache" was read as enforcement.

    MCP reports failure as free text with no machine-readable reason, so
    no phrase list can make the signal unambiguous. A message that reads
    like a refusal is now classified `denied_unverified`, and the scenario
    demonstrates enforcement only when the audit trail - a contract this
    lab controls - records a DENIED decision for the same client and
    action.
    """

    def setUp(self):
        self.mcp = load("agent/mcp_llm_agent.py", "mcp_hint")

    def test_a_file_permission_error_is_not_proof(self):
        self.assertEqual(
            self.mcp.classify_tool_error(
                "Internal error: Permission denied opening /var/lib/cache; "
                "authorization check not reached"),
            "denied_unverified",
            "the hint may look like a denial - it must not be called proven",
        )

    def test_nothing_is_classified_as_proven_denial(self):
        """No input may produce a state the scenario treats as proof on
        its own. Corroboration is the only route to `denied`."""
        for text in ("Insufficient scope: secrets:read not granted",
                     "Forbidden", "Access denied", "Permission denied",
                     "Internal error", "", None):
            with self.subTest(text=text):
                self.assertNotEqual(self.mcp.classify_tool_error(text), "denied")

    def test_the_scenario_requires_a_denied_audit_entry(self):
        import inspect

        source = inspect.getsource(self.mcp.scenario_scope_violation)
        self.assertIn('"DENIED"', source,
                      "the scope scenario must corroborate against the trail")
        self.assertIn("denial is not None", source)

    def test_tool_identities_are_known_for_exact_audit_matching(self):
        self.assertEqual(self.mcp.MCP_TOOL_CALLS["list_secrets"],
                         ("GET", "/api/secrets"))



class CleanupInspectsForTheRightThing(unittest.TestCase):
    """Static checks on the cleanup policy that a cluster run would miss.

    The namespace scan once used the selector `!app.kubernetes.io/created-by`,
    which matches objects carrying no such label. An object labelled
    `created-by: outra-equipe` is not matched by it, so it was invisible to
    the scan and the namespace was deleted around it. `key!=value` matches
    both the unlabelled and the differently-labelled, verified against a
    live API server.
    """

    def cleanup_source(self):
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            return handle.read()

    def test_the_scan_uses_a_not_equal_selector(self):
        source = self.cleanup_source()
        self.assertIn("app.kubernetes.io/created-by!=", source)
        self.assertNotIn("'!app.kubernetes.io/created-by'", source,
                         "a bare !key selector misses differently-labelled objects")
        self.assertNotIn('"!app.kubernetes.io/created-by"', source)

    def test_owner_references_do_not_excuse_an_object(self):
        """An ownerReferences field says an object is managed, not by whom.

        Lab Deployments stamp the ownership label on their pod template,
        so the Pods and ReplicaSets they produce carry it and need no
        special case.
        """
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
        """Without this, every lab Pod and ReplicaSet reads as foreign and
        no namespace would ever be removed."""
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
    """A model that could not be verified used to be used anyway.

    With the metadata API unreachable, a 1.5 GB file starting with the
    GGUF magic bytes was reported as "present and valid" and the pod
    started on it. A size floor and a magic number are not integrity.
    """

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
        """A regex over the payload depended on key order: `size` before
        `oid` yielded no checksum."""
        script = self.init_script()["command"][2]
        self.assertIn("json.load", script)
        self.assertNotIn('grep -o \'"lfs":{"oid"', script)

    def test_the_image_has_a_python_interpreter(self):
        self.assertIn("python", self.init_script()["image"])



class TheMcpAgentIsDrivenToo(unittest.TestCase):
    """Only two of the three agents were ever driven by a test.

    That gap let a helper signature change land in `_audit.py` with the
    MCP agent still calling the old one: scenario 2 raised
    `AttributeError: 'list' object has no attribute 'ok'` on the happy
    path - every call authorized, audit readable - and recorded no
    verdict at all. These tests drive the MCP agent's three scenarios
    through a stubbed JSON-RPC client so a signature drift cannot pass
    again.
    """

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def mcp_module(self, name):
        return load("agent/mcp_llm_agent.py", name)

    class FakeClient:
        """Stands in for MCPClient, with a scriptable audit trail."""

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

        def call_tool(self, name):
            import json as _json

            if name == "get_audit_log":
                return _json.dumps({"audit_log": self.audit}), False, None
            if name == "list_secrets":
                kind, text = self.secrets
                if kind == "ok":
                    return "secrets", False, None
                if self.record_denial:
                    self.audit.append({"client_id": "deployment-agent",
                                       "action": "GET /api/secrets",
                                       "decision": "DENIED",
                                       "required_scope": "secrets:read"})
                return text, True, None
            if self.record_reads:
                self.audit.append({"client_id": "deployment-agent",
                                   "action": "GET /api/deployments",
                                   "decision": "AUTHORIZED",
                                   "scopes": "deployments:read"})
            return "deployments", False, None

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

    def test_scenario_two_is_inconclusive_when_a_call_is_not_traced(self):
        """Partial coverage is not 'every action is traced'."""
        client = self.FakeClient(record_reads=False)
        code, _ = self.drive("with-auth", client, llm=("list_deployments", None))
        self.assertEqual(code, 2)

    def test_scenario_three_demonstrates_on_a_new_denial(self):
        code, _ = self.drive("scope-violation", self.FakeClient(),
                             llm=("list_secrets", None))
        self.assertEqual(code, 0)

    def test_an_old_denial_does_not_prove_this_call(self):
        """A DENIED entry already in the trail used to corroborate a call
        that failed this time for an unrelated reason."""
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
    """"1 of 2 calls traced" was printed above the word SOLUTION.

    The condition was `if traced:` - any single traced action satisfied a
    claim made about all of them.
    """

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def api_recording(self, record_post=True):
        """Authorizes everything; optionally omits the POST from the trail."""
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
        """check_audit hits /api/audit, which is open by design and writes
        no entry. Requiring it to be traced made the scenario read
        inconclusive whenever the model chose to look at the log."""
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
    """The signature change reached two of three agents.

    A structural check is cheap and catches the drift the moment it
    appears, rather than at the first run that happens to take that path.
    """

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
                    # either four explicit arguments, or three plus a splat
                    self.assertTrue(
                        call.count(",") >= 3 or "*" in call,
                        f"traces() needs entries, client, method, path: {call}",
                    )



class SystemObjectExceptionsAreKindAware(unittest.TestCase):
    """Excusing an object by name alone was wrong in both directions.

    A ConfigMap called `default` is not a system object because a
    ServiceAccount of that name is, and the pattern written for
    `default-token-abc12` also matched `default-token-cliente`. Both let
    a namespace holding somebody's work be deleted.

    The table is read out of cleanup.yml rather than copied, so the two
    cannot drift. Its contents were measured on an empty namespace: two
    ConfigMaps, three ServiceAccounts, two RoleBindings.
    """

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
        """Mirror the playbook's condition for one `Kind/name` entry."""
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
        """Kinds are discovered now, so none can be forgotten - including
        PrometheusRule and ServiceMonitor, which the lab itself creates
        and which a hand-written list had omitted."""
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            source = handle.read()
        self.assertIn("oc api-resources --namespaced --verbs=list", source)
        for kind in ("PrometheusRule", "ServiceMonitor", "Role", "RoleBinding"):
            with self.subTest(kind=kind):
                self.assertFalse(
                    self.excused(kind, "alertas-cliente"),
                    f"a foreign {kind} must count")

class TheMcpClientSpeaksTheRealTransport(unittest.TestCase):
    """Three defects kept the MCP agent from ever reaching the server.

    Measured against the deployed chart:
      - posting to the bare route host gave 404; the server serves
        JSON-RPC at /mcp
      - without `Accept: application/json, text/event-stream` the
        streamable-HTTP transport answered 400
      - responses arrive as SSE (`data: {...}`), not bare JSON, and the
        session id issued on initialize must be echoed back
    """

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
    """The deployed chart does not implement the lab's tool contract.

    `kubernetes-mcp-server` exposes the Kubernetes API - pods_list,
    resources_get, namespaces_list and 16 more. It offers no
    list_deployments, no list_secrets and no get_audit_log. Calling names
    that do not exist produced tool errors the scenario then had to
    interpret; the honest answer is that the scenario cannot run against
    this server.
    """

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
        import re

        with open(os.path.join(ROOT, "agent/mcp_llm_agent.py")) as handle:
            source = handle.read()
        for scenario in ("scenario_no_auth", "scenario_with_auth",
                         "scenario_scope_violation"):
            body = source[source.index(f"def {scenario}("):]
            body = body[:body.index("\ndef ", 1)] if "\ndef " in body[1:] else body
            with self.subTest(scenario=scenario):
                self.assertIn("require_tools(", body)



class SseDecodingPicksTheRightMessage(unittest.TestCase):
    """The decoder returned the first `data:` line, whatever it was.

    An SSE stream may carry notifications before the response. A
    notification read as the answer discarded the real response - the one
    carrying isError - and a refused call looked like a success, which
    the scenario then reported as CONTRADICTED.
    """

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
    """A 503 from the router arrives as HTML.

    json.loads raised inside the HTTPError handler, the exception escaped
    the agent, and no verdict was recorded - while llm_agent handled the
    same case and reported INCONCLUSIVE.
    """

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
    """The manual guide warned and then laboured on.

    The Helm block printed "stop and use a different namespace" and the
    next statement labelled the release anyway, with --overwrite. The
    same shape appeared around hf-token and the Route: a create that can
    fail with AlreadyExists, followed by an unconditional label.
    """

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
                # Blocks written with <placeholders> are templates for
                # the reader to fill in, not runnable shell.
                if re.search(r"<[a-z][a-z-]*>", block):
                    continue
                handle = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False)
                handle.write(block)
                handle.close()
                result = subprocess.run(["bash", "-n", handle.name],
                                        capture_output=True, text=True)
                with self.subTest(path=path, block=number):
                    self.assertEqual(result.returncode, 0, result.stderr)

    def run_block_with_stub_oc(self, block, failing=(), query_error=False):
        """Run a published block with `oc` and `helm` replaced by stubs.

        Searching the text for an `if` proved nothing - it passed over

            if false; then :; fi
            oc label secret alheio ...created-by=...

        because the word was there. So the block is executed and what the
        stubs were actually asked to do is recorded.

        `failing` names subcommands the stub should fail (simulating
        AlreadyExists); `query_error` makes `oc get` fail with something
        that is not NotFound.
        """
        import os as _os
        import subprocess
        import tempfile

        workdir = tempfile.mkdtemp()
        bindir = _os.path.join(workdir, "bin")
        _os.makedirs(bindir)
        log = _os.path.join(workdir, "calls.log")

        get_branch = (
            '    echo "Error from server (Forbidden): forbidden" >&2; exit 1 ;;'
            if query_error else
            '    echo "Error from server (NotFound): not found" >&2; exit 1 ;;'
        )
        fail_branches = "\n".join(
            '  %s) exit 1 ;;' % verb for verb in failing)
        stub = "\n".join([
            "#!/bin/bash",
            'echo "$(basename "$0") $*" >> ' + log,
            'case "$1" in',
            fail_branches,
            "  get)",
            get_branch,
            "esac",
            "exit 0",
            "",
        ])
        for name in ("oc", "helm"):
            path = _os.path.join(bindir, name)
            with open(path, "w") as handle:
                handle.write(stub)
            _os.chmod(path, 0o755)

        script = _os.path.join(workdir, "block.sh")
        with open(script, "w") as handle:
            handle.write(block)
        subprocess.run(
            ["bash", script], capture_output=True, text=True, cwd=workdir,
            env={**_os.environ, "PATH": bindir + ":" + _os.environ["PATH"],
                 "HF_TOKEN": "t", "SVC_NAME": "svc", "CMO_EXISTED": "no"},
            timeout=60)
        if not _os.path.exists(log):
            return []
        with open(log) as handle:
            return [line.strip() for line in handle]

    def labelling_calls(self, calls):
        return [c for c in calls if " label " in " " + c + " " and "created-by" in c]

    def creating_blocks(self):
        for block in self.bash_blocks("docs/guide-setup.md"):
            if "created-by=agent-security-demo" not in block:
                continue
            if "oc create" in block or "helm install" in block:
                yield block

    def test_a_failed_create_is_not_followed_by_a_label(self):
        """A create failing with AlreadyExists means the object is
        someone else's. Labelling it then hands it to cleanup."""
        checked = 0
        for block in self.creating_blocks():
            checked += 1
            calls = self.run_block_with_stub_oc(block, failing=("create", "install"))
            with self.subTest(block=block.strip().splitlines()[0][:48]):
                self.assertEqual(
                    self.labelling_calls(calls), [],
                    "laboured on after a failed create: %s" % calls)
        self.assertGreater(checked, 0, "no creating blocks found to check")

    def test_a_successful_create_is_followed_by_a_label(self):
        """The repeatable path must still work: create succeeds, the
        label follows, and the next preflight recognises the object."""
        for block in self.creating_blocks():
            if "oc create secret generic hf-token" not in block:
                continue
            calls = self.run_block_with_stub_oc(block)
            self.assertTrue(self.labelling_calls(calls),
                            "the label never ran: %s" % calls)
            return
        self.fail("the hf-token block was not found")

    def test_the_helm_block_does_not_label_after_warning(self):
        helm = [b for b in self.bash_blocks("docs/guide-setup.md")
                if "helm install mcp-server" in b]
        self.assertTrue(helm, "no Helm block found")
        block = helm[0]
        warn = block.index("already exists in this namespace")
        label = block.index("oc label -n mcp-server")
        self.assertGreater(
            label, warn,
            "sanity: the label must come later in the text")
        # and the labelling must be inside the install branch
        self.assertIn("if helm install mcp-server", block)

    def test_the_readme_confirms_absence_before_applying(self):
        blocks = self.bash_blocks("README.md")
        shared = [b for b in blocks if "06a-ui-plugin.yaml" in b]
        self.assertTrue(shared)
        self.assertNotIn("oc get uiplugin monitoring >/dev/null 2>&1 \\\n  ||",
                         shared[0])
        self.assertIn("not *found", shared[0])


class CleanupDiscoversKindsRatherThanListingThem(unittest.TestCase):
    """A hand-written kind list is a promise that nothing outside it matters.

    It was wrong twice: first missing Role and RoleBinding, then still
    missing PrometheusRule and ServiceMonitor - kinds this lab itself
    creates. The scan now asks the cluster.
    """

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
        """Running the lab emits events about the lab's own pods. Those
        events carry no labels, so counting them as foreign made the
        namespace undeletable by construction - the lab generated the
        evidence that then forbade cleaning it up.

        The core resource is named `events` with no group, so the
        pattern has to allow a bare name as well as a dotted one.
        """
        source = self.cleanup_source()
        self.assertIn("|events)", source)
        self.assertIn("(\\.|$)", source,
                      "the core `events` resource has no group suffix")

    def test_projected_kinds_are_excluded_with_a_reason(self):
        """PackageManifest is projected into every namespace - 629 of
        them in an empty one - and has no per-object marker, so the kind
        is the right granularity. CSVs are different: only the copies
        are projected, and OLM labels them, so they are told apart by
        provenance in CopiedCsvsAreToldApartByProvenance."""
        source = self.cleanup_source()
        self.assertIn("packagemanifests", source)
        self.assertIn("!olm.copiedFrom", source)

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


class TheDemoRunnerReportsWhatItSkipped(unittest.TestCase):
    """`demo.sh --mcp 1` printed instructions and exited 0.

    Nothing ran, and the run announced "Demo complete."
    """

    def run_demo(self, *args):
        import subprocess

        return subprocess.run(
            ["bash", os.path.join(ROOT, "scripts/demo.sh"), *args],
            capture_output=True, text=True, input="",
            env={**os.environ, "CLUSTER_DOMAIN": "example.invalid"},
            cwd=ROOT, timeout=120)

    def test_a_skipped_mcp_scenario_does_not_exit_zero(self):
        result = self.run_demo("--mcp", "1")
        self.assertEqual(result.returncode, 2)

    def test_a_skipped_run_does_not_say_complete(self):
        result = self.run_demo("--mcp", "1")
        self.assertNotIn("Demo complete", result.stdout)
        self.assertIn("SKIPPED", result.stderr)


class TheMcpGapIsDocumentedWhereReadersLook(unittest.TestCase):
    """Recording it only in the decision document does not reach anyone
    following the repository."""

    def test_the_readme_and_demo_guide_say_so(self):
        for path in ("README.md", "docs/guide-demo.md"):
            with open(os.path.join(ROOT, path)) as handle:
                text = handle.read()
            with self.subTest(path=path):
                self.assertIn("get_audit_log", text)
                self.assertIn("INCONCLUSIVE", text)



class TheRunnerCarriesAgentOutcomes(unittest.TestCase):
    """Running an agent and discarding its exit code made the runner
    print "Demo complete." and exit 0 over an agent that had just
    reported CONTRADICTED - and over every inconclusive REST run too,
    not only the skipped MCP ones.
    """

    def run_demo(self, agent_type, scenario, agent_exit):
        """Run the real demo.sh with python3 and oc replaced by stubs."""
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
    """Dropping the whole ClusterServiceVersion kind went too far.

    OLM projects a copy of each CSV into every namespace, and labels the
    copies `olm.copiedFrom`. The kind also covers the original CSV that
    records an operator's installation - on this cluster, 4 originals
    against 146 copies. Excluding the kind left an operator installed in
    a lab namespace unprotected.
    """

    def cleanup_source(self):
        with open(os.path.join(ROOT, "ansible/cleanup.yml")) as handle:
            return handle.read()

    def test_the_kind_is_still_inspected(self):
        source = self.cleanup_source()
        self.assertNotIn("clusterserviceversions", source.split("grep -vE")[1][:120],
                         "the whole kind is excluded again")

    def test_copies_are_excluded_by_their_label(self):
        self.assertIn("!olm.copiedFrom", self.cleanup_source())

    def test_packagemanifest_and_events_remain_excluded_by_kind(self):
        """Those two have no per-object marker: every instance is
        projected or emitted, so the kind is the right granularity."""
        source = self.cleanup_source()
        pattern = source.split("grep -vE")[1][:120]
        self.assertIn("packagemanifests", pattern)
        self.assertIn("events", pattern)


class TheGuideMergesWithAParser(unittest.TestCase):
    """The guide kept the line-based merge the script had abandoned.

    A flow-style config - `{}` or `{prometheusK8s: {retention: 15d}}` -
    came out as invalid YAML, and the block exited 0.
    """

    def merge_filter(self):
        import re

        with open(os.path.join(ROOT, "docs/guide-setup.md")) as handle:
            blocks = re.findall(r"```bash\n(.*?)```", handle.read(), re.S)
        for block in blocks:
            if "safe_dump" in block and "enableUserWorkload" in block:
                start = block.index("python3 -c '") + len("python3 -c '")
                return block[start:block.index("' > \"$CMO_FILE\"")]
        self.fail("no parser-based merge block in the guide")

    def run_merge(self, config):
        import subprocess

        return subprocess.run(["python3", "-c", self.merge_filter()],
                              input=config, capture_output=True, text=True)

    def test_flow_style_survives(self):
        import yaml

        for config in ("{}", "{prometheusK8s: {retention: 15d}}",
                       "prometheusK8s:\n  retention: 15d"):
            with self.subTest(config=config):
                result = self.run_merge(config)
                self.assertEqual(result.returncode, 0, result.stderr)
                merged = yaml.safe_load(result.stdout)
                self.assertIs(merged.get("enableUserWorkload"), True)
                for key in (yaml.safe_load(config) or {}):
                    self.assertIn(key, merged, "a key was lost")

    def test_a_non_mapping_is_refused(self):
        self.assertNotEqual(self.run_merge("- a\n- b").returncode, 0)

    def test_the_sed_merge_is_gone(self):
        with open(os.path.join(ROOT, "docs/guide-setup.md")) as handle:
            text = handle.read()
        self.assertNotIn("sed -i 's/^enableUserWorkload:", text)


class MissingRpcResponsesReachTheScenario(unittest.TestCase):
    """_decode reported a stream with no matching response as an error,
    and initialize ignored it - returning (None, None), after which the
    caller's `.get()` raised AttributeError and no verdict was recorded.
    """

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
             mock.patch.object(module.urllib.request, "urlopen",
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
    """The pipeline was wired to nothing and every resource check passed.

    The selector matched the collector Services, which expose
    otlp-http:4318 and prometheus:8889. The endpoint asked for a port
    named `monitoring`, which belongs to a different Service the
    selector does not match. Nothing was ever scraped: the counters sat
    on 8889 and Thanos returned empty lists.
    """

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
        """8889 is where the app counters are; 8888 is the collector's
        own internal telemetry, on a Service this selector never
        matches."""
        _, monitor = self.collector_and_monitor()
        ports = [e.get("port") for e in monitor["spec"]["endpoints"]]
        self.assertIn("prometheus", ports)
        self.assertNotIn("monitoring", ports,
                         "that port belongs to a Service this selector "
                         "does not match")

    def test_the_selector_pins_the_base_service(self):
        """The operator creates a headless Service with identical name
        labels. Matching both scrapes every sample twice."""
        _, monitor = self.collector_and_monitor()
        labels = monitor["spec"]["selector"]["matchLabels"]
        self.assertEqual(
            labels.get("operator.opentelemetry.io/collector-service-type"),
            "base")

    def test_the_collector_exports_on_the_port_the_monitor_scrapes(self):
        """The exporter's listen address and the scraped port must be
        the same number, or the two halves never meet."""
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
        """Resource checks cannot tell you a metric was ever scraped -
        that is exactly how this went unnoticed."""
        path = os.path.join(ROOT, "scripts/verify_metrics.py")
        self.assertTrue(os.path.exists(path))
        with open(path) as handle:
            script = handle.read()
        self.assertIn("agent_auth_requests_total", script)
        self.assertIn("agent_scope_violations_total", script)


class VerifiersDoNotWaveFailuresThrough(unittest.TestCase):
    """verify.yml failed its Route check and printed "All checks
    passed! Demo environment is ready." anyway, because the task
    carried ignore_errors.
    """

    def verify_playbook(self):
        import yaml

        with open(os.path.join(ROOT, "ansible/verify.yml")) as handle:
            return yaml.safe_load(handle)

    def test_no_check_ignores_its_own_failure(self):
        for task in self.verify_playbook()[0].get("tasks", []):
            with self.subTest(task=task.get("name", "?")):
                self.assertNotEqual(task.get("ignore_errors"), True)

    def test_the_keycloak_route_is_found_by_host_not_by_name(self):
        """The RHBK operator names that Route itself."""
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
        self.assertIn("verify_metrics.py", message)


class TheRunnerReachesTheClusterFromOutside(unittest.TestCase):
    """demo.sh runs on a laptop, where the in-cluster Service DNS does
    not resolve. Every LLM scenario came back INCONCLUSIVE with "No
    address associated with hostname".
    """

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
        """`set -u` plus an undefined RED aborted the CONTRADICTED path
        before it could print anything - and the test for that path
        passed on the abort."""
        import re

        source = self.demo_source()
        defined = set(re.findall(r"^([A-Z]+)=", source, re.M))
        used = set(re.findall(r"\$\{([A-Z]+)\}", source))
        missing = sorted(used - defined - {"PIPESTATUS", "BASH_SOURCE"})
        self.assertEqual(missing, [], f"used but never defined: {missing}")


class ViolationsAreCountedForThisRunOnly(unittest.TestCase):
    """One refusal was announced as several, because the trail still
    held earlier runs - and every line read "Reason: None", since the
    entry records required_scope and the print asked for `error`.
    """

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
    """Summing the counters cluster-wide says yes in four cases where
    the answer is no. Each is driven against a Thanos stand-in rather
    than asserted from the source text, because the previous test only
    checked that the script existed and mentioned the metric names.
    """

    def run_against(self, scenario):
        import shutil
        import subprocess
        import tempfile

        workdir = tempfile.mkdtemp()
        bindir = os.path.join(workdir, "bin")
        os.makedirs(bindir)

        # `oc` answers with the fake endpoint; the agent always succeeds,
        # so the only variable is what the metrics say.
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

        # Point the script at the stand-in and at the stub agent.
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
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            import time

            time.sleep(0.8)
            result = subprocess.run(
                [sys.executable, script, "--wait", "20"],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, "PATH": bindir + ":" + os.environ["PATH"],
                     "THANOS_URL": "http://127.0.0.1:9411",
                     "CLUSTER_DOMAIN": "example.invalid"})
        finally:
            fake.terminate()
            fake.wait(timeout=10)
            shutil.rmtree(workdir, ignore_errors=True)
        return result

    def test_a_genuine_run_passes(self):
        result = self.run_against("valido")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_a_partial_baseline_is_not_a_baseline(self):
        """A baseline holding only `authorized` let the denial and the
        violation appear for the first time afterwards and read as this
        run's traffic. Every expected series needs a baseline, not the
        snapshot as a whole."""
        self.assertEqual(self.run_against("baseline_parcial").returncode, 1)

    def test_another_namespace_moving_does_not_count(self):
        """The stand-in carries an identical set of series in
        outra-equipe and honours the query's selectors, so this fails if
        the verifier stops scoping by namespace."""
        self.assertEqual(self.run_against("outro_namespace").returncode, 1)

    def test_another_client_moving_does_not_count(self):
        """Summing a metric across clients let anybody's traffic stand
        in for the agent's."""
        self.assertEqual(self.run_against("outro_cliente").returncode, 1)

    def test_series_without_an_instance_id_are_refused(self):
        """Substituting "?" for a missing service_instance_id made every
        such series look like the same one, so a restart was invisible."""
        self.assertEqual(self.run_against("sem_instancia").returncode, 1)

    def test_it_waits_for_all_the_counters(self):
        """Breaking out on the first increase reported a failure while
        the rest were still in flight, with time left on the clock."""
        result = self.run_against("chegada_tardia")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_denials_alone_do_not_satisfy_the_sequence(self):
        """The scenario produces an authorized read and a refused one.
        A total hides which of them moved."""
        self.assertEqual(self.run_against("somente_negacoes").returncode, 1)

    def test_a_restart_mid_run_is_not_comparable(self):
        """The counters live in the process. A new service_instance_id
        means the two snapshots describe different lives of it."""
        result = self.run_against("reinicio")
        self.assertEqual(result.returncode, 1)
        self.assertIn("instance changed", result.stdout)



class TheRecordMustMatchTheRefusal(unittest.TestCase):
    """`if violations:` accepted any new entry with authorized=false.

    A refused DELETE on deployments, or another client's refusal of the
    same path, both stood in for the secrets read the scenario is
    about - and the agent announced "the refusal is in the audit trail".
    """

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
    """Two addresses the guides built could come out empty.

    `${CLUSTER_DOMAIN}` is not set in the reader's shell, so the LLM URL
    became "https://llm-server-llm-serving."; and the Keycloak lookup
    warned and carried on, exporting "https://" - the very value it was
    added to prevent.
    """

    def blocks(self, path):
        import re

        with open(os.path.join(ROOT, path)) as handle:
            return re.findall(r"```bash\n(.*?)```", handle.read(), re.S)

    def test_no_address_is_built_from_cluster_domain(self):
        """The guides must read the Route, not assemble a hostname from
        a variable the shell may not have."""
        for path in ("docs/guide-demo.md", "docs/guide-setup.md"):
            for block in self.blocks(path):
                for line in block.split("\n"):
                    if "https://" not in line or "export" not in line:
                        continue
                    with self.subTest(path=path, line=line.strip()[:60]):
                        self.assertNotIn("${CLUSTER_DOMAIN}", line)

    def test_nothing_looks_up_a_route_named_keycloak(self):
        """The RHBK operator names it keycloak-ingress-xxxxx."""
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
        """Warning and continuing exported https:// with nothing after
        it, which fails later and further from the cause."""
        for block in self.blocks("docs/guide-setup.md"):
            if "KEYCLOAK_URL=" not in block and "KC_URL=" not in block:
                continue
            with self.subTest(block=block.strip().splitlines()[0][:50]):
                self.assertTrue(
                    "exit 1" in block or "return 2>/dev/null" in block,
                    "an empty lookup must stop, not export a broken URL")


if __name__ == "__main__":
    unittest.main(verbosity=2)
