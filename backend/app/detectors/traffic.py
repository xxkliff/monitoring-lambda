"""Collect HTTP traffic signals for overload detection."""

# TODO: Считай входящие запросы к чату и ответы с кодами HTTP 5xx.
# TODO: Исключи проверки работоспособности и запросы метрик.
# TODO: Используй метки с ограниченным набором значений. Частоту запросов вычисляй в Prometheus.
# TODO: Считай всплеск трафика признаком возможной перегрузки. Сам по себе он не подтверждает DDoS.

from prometheus_client import Counter, Gauge, Histogram
from time import monotonic
from starlette.types import ASGIApp, Scope, Receive, Send, Message

REQUESTS_TOTAL = Counter(
    "mai_http_requests_total",
    "Total number of incoming HTTP requests",
)

ERRORS_TOTAL = Counter(
    "mai_http_errors_total",
    "Total number of HTTP 5xx responses",
)

IN_PROGRESS = Gauge(
    "mai_http_requests_in_progress",
    "Number of HTTP requests currently being processed",
)

DURATION = Histogram(
    "mai_http_request_duration_seconds",
    "HTTP request processing duration in seconds",
)

class TrafficMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.excluded_paths = {"/health", "/ready", "/metrics"}
        self.requests_total = REQUESTS_TOTAL
        self.errors_total = ERRORS_TOTAL
        self.in_progress = IN_PROGRESS
        self.duration = DURATION
    def should_ignore(self, path: str) -> bool:
        return path in self.excluded_paths
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.should_ignore(scope["path"]) is True:
            await self.app(scope, receive, send)
            return
        self.requests_total.inc()
        self.in_progress.inc()
        start_time = monotonic()
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started

            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]

                if 500 <= status_code < 600:
                    self.errors_total.inc()

            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)

        except Exception:
            if not response_started:
                self.errors_total.inc()
            raise

        finally:
            self.in_progress.dec()
            duration = monotonic() - start_time
            self.duration.observe(duration)