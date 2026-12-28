"""Self-tests for the Mock LLM server (standard, streaming, and error injection)."""
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import mock_llm


class MockLLMTests(unittest.TestCase):
    def _run_server(self, cfg: mock_llm.MockConfig):
        server = ThreadingHTTPServer(("127.0.0.1", 0), mock_llm.make_handler(cfg))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{port}"

    def test_chat_completion_and_streaming(self):
        base = self._run_server(mock_llm.MockConfig(latency_ms=0, jitter_ms=0))
        req = Request(
            base + "/v1/chat/completions",
            data=json.dumps({"model": "mock-mai-flash", "messages": [{"role": "user", "content": "Привет"}]}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
            self.assertEqual(resp.status, 200)
            self.assertIn("usage", data)
            self.assertEqual(data["choices"][0]["finish_reason"], "stop")

        stream_req = Request(
            base + "/v1/chat/completions",
            data=json.dumps({"model": "mock-mai-flash", "stream": True, "messages": []}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(stream_req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("data: [DONE]", raw)

    def test_fault_injection(self):
        base = self._run_server(mock_llm.MockConfig(latency_ms=0, jitter_ms=0, error_rate=1.0, error_status=503))
        req = Request(
            base + "/v1/chat/completions",
            data=json.dumps({"model": "mock-mai-flash", "messages": []}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 503)
