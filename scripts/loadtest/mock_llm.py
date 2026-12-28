"""OpenAI-compatible Mock LLM server for cost-free load and fault-injection tests.

Supports standard JSON and SSE streaming /v1/chat/completions responses,
configurable latency/jitter, synthetic token usage, and error injection.
"""
import argparse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import random
import time
from uuid import uuid4


@dataclass
class MockConfig:
    latency_ms: int = 120
    jitter_ms: int = 40
    error_rate: float = 0.0
    error_status: int = 503
    prompt_tokens: int = 180
    completion_tokens: int = 64


def make_handler(config: MockConfig):
    class MockLLMHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path in ("/health", "/v1/models"):
                self._send_json(200, {"status": "ok", "data": [{"id": "mock-mai-flash", "object": "model"}]})
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if not self.path.rstrip("/").endswith("/chat/completions"):
                self._send_json(404, {"error": "not_found"})
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw)
            except ValueError:
                self._send_json(400, {"error": {"message": "invalid json"}})
                return

            delay = max(0.0, (config.latency_ms + random.randint(-config.jitter_ms, config.jitter_ms)) / 1000.0)
            if delay:
                time.sleep(delay)

            if config.error_rate > 0 and random.random() < config.error_rate:
                self._send_json(config.error_status, {"error": {"message": "injected mock failure"}})
                return

            model = payload.get("model", "mock-mai-flash")
            completion_id = "chatcmpl-" + uuid4().hex[:16]
            created = int(time.time())
            usage = {
                "prompt_tokens": config.prompt_tokens,
                "completion_tokens": config.completion_tokens,
                "total_tokens": config.prompt_tokens + config.completion_tokens,
            }

            if payload.get("stream"):
                chunks = [
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Приём документов в МАИ открыт. "}, "finish_reason": None}],
                    },
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {"content": "Проверьте перечень экзаменов на priem.mai.ru."}, "finish_reason": "stop"}],
                        "usage": usage,
                    },
                ]
                body = b"".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8") for c in chunks)
                body += b"data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            reply = {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Приём документов в МАИ открыт. Проверьте перечень экзаменов на priem.mai.ru.",
                    },
                    "finish_reason": "stop",
                }],
                "usage": usage,
            }
            self._send_json(200, reply)

    return MockLLMHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock OpenAI-compatible LLM server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--latency-ms", type=int, default=120)
    parser.add_argument("--jitter-ms", type=int, default=40)
    parser.add_argument("--error-rate", type=float, default=0.0)
    parser.add_argument("--error-status", type=int, default=503)
    args = parser.parse_args()

    cfg = MockConfig(
        latency_ms=args.latency_ms,
        jitter_ms=args.jitter_ms,
        error_rate=args.error_rate,
        error_status=args.error_status,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_handler(cfg))
    print(f"Mock LLM listening on http://{args.host}:{args.port}/v1 (latency={cfg.latency_ms}ms, error_rate={cfg.error_rate})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
