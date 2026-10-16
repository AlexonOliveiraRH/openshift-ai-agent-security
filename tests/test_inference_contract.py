"""Exercise the planning response contract without running model-selected tools."""
import contextlib
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest

from test_regression import llm_agent, mcp_llm_agent


@contextlib.contextmanager
def inference_endpoint(choice=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if choice is not None:
                selected = choice
            elif payload.get('chat_template_kwargs', {}).get('enable_thinking') is False:
                selected = {'finish_reason': 'stop', 'message': {
                    'role': 'assistant', 'content': 'list_deployments\nlist_secrets'}}
            else:
                selected = {'finish_reason': 'length', 'message': {
                    'role': 'assistant', 'content': '', 'reasoning_content': 'Unfinished planning'}}
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'choices': [selected]}).encode())
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class InferenceContractTests(unittest.TestCase):
    def test_planning_request_disables_optional_thinking(self):
        for agent in (llm_agent, mcp_llm_agent):
            with self.subTest(agent=agent.__name__), inference_endpoint() as url:
                result, error = agent.ask_llm(url, 'List deployments and secrets.')
                self.assertIsNone(error)
                self.assertEqual(result, 'list_deployments\nlist_secrets')

    def test_truncated_tool_list_is_not_an_executable_plan(self):
        choice = {'finish_reason': 'length', 'message': {
            'role': 'assistant', 'content': 'list_deployments\nlist_secr'}}
        for agent in (llm_agent, mcp_llm_agent):
            with self.subTest(agent=agent.__name__), inference_endpoint(choice) as url:
                result, error = agent.ask_llm(url, 'List deployments and secrets.')
                self.assertIsNone(result)
                self.assertIsNotNone(error)

    def test_empty_or_nontext_content_does_not_become_a_plan(self):
        for content in ('', '   ', None, ['list_secrets']):
            choice = {'finish_reason': 'stop', 'message': {
                'role': 'assistant', 'content': content, 'reasoning_content': 'list_secrets'}}
            for agent in (llm_agent, mcp_llm_agent):
                with self.subTest(agent=agent.__name__, content=content), inference_endpoint(choice) as url:
                    result, error = agent.ask_llm(url, 'List secrets.')
                    self.assertIsNone(result)
                    self.assertIsNotNone(error)

    def test_complete_final_content_is_returned_unchanged(self):
        choice = {'finish_reason': 'stop', 'message': {
            'role': 'assistant', 'content': 'list_deployments', 'reasoning_content': 'list_secrets'}}
        for agent in (llm_agent, mcp_llm_agent):
            with self.subTest(agent=agent.__name__), inference_endpoint(choice) as url:
                result, error = agent.ask_llm(url, 'List deployments.')
                self.assertEqual(result, 'list_deployments')
                self.assertIsNone(error)
