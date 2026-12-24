"""ASGI traffic middleware tests with isolated Prometheus metrics."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from app.detectors import traffic


@pytest.fixture
def metrics(monkeypatch):
    registry = CollectorRegistry()
    for name, kind, key in (
        ("REQUESTS_TOTAL", Counter, "requests"),
        ("ERRORS_TOTAL", Counter, "errors"),
        ("IN_PROGRESS", Gauge, "active"),
        ("DURATION", Histogram, "seconds"),
    ):
        monkeypatch.setattr(traffic, name, kind(key, key, registry=registry))

    def snapshot():
        return tuple(registry.get_sample_value(key) for key in (
            "requests_total", "errors_total", "active", "seconds_count", "seconds_sum"
        ))

    return snapshot


def http(path="/chat/sessions"):
    return {"type": "http", "path": path, "method": "POST"}


@pytest.mark.parametrize("scope", [
    http("/health"), http("/ready"), http("/metrics"),
    {"type": "lifespan"}, {"type": "websocket", "path": "/chat"},
])
def test_bypass_forwards_once_with_no_metrics(metrics, scope):
    app, receive, send = AsyncMock(), AsyncMock(), AsyncMock()
    asyncio.run(traffic.TrafficMiddleware(app)(scope, receive, send))
    app.assert_awaited_once_with(scope, receive, send)
    assert metrics() == (0, 0, 0, 0, 0)


@pytest.mark.parametrize("status, errors", [(200, 0), (404, 0), (499, 0), (500, 1), (599, 1)])
def test_response_forwarded_and_counted_once(metrics, monkeypatch, status, errors):
    clock = iter([10.0, 12.5])
    monkeypatch.setattr(traffic, "monotonic", lambda: next(clock))
    events = [
        {"type": "http.response.start", "status": status, "headers": [(b"x-id", b"1")]},
        {"type": "http.response.body", "body": b"first", "more_body": True},
        {"type": "http.response.body", "body": b"last"},
    ]
    receive = AsyncMock(return_value={"type": "http.request", "body": b"input"})
    send = AsyncMock()

    async def app(scope, read, write):
        assert metrics() == (1, 0, 1, 0, 0)
        assert (await read())["body"] == b"input"
        for event in events:
            await write(event)

    asyncio.run(traffic.TrafficMiddleware(app)(http(), receive, send))
    assert [call.args[0] for call in send.await_args_list] == events
    assert metrics() == (1, errors, 0, 1, 2.5)


@pytest.mark.parametrize("status, errors", [(None, 1), (503, 1), (200, 0)])
def test_exception_propagates_without_double_counting(metrics, status, errors):
    async def app(scope, receive, send):
        if status is not None:
            await send({"type": "http.response.start", "status": status})
        raise RuntimeError("request failed")

    with pytest.raises(RuntimeError, match="request failed"):
        asyncio.run(traffic.TrafficMiddleware(app)(http(), AsyncMock(), AsyncMock()))
    assert metrics()[:4] == (1, errors, 0, 1)


def test_cancelled_request_releases_gauge(metrics):
    async def app(scope, receive, send):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(traffic.TrafficMiddleware(app)(http(), AsyncMock(), AsyncMock()))
    assert metrics()[:4] == (1, 0, 0, 1)


def test_overlapping_requests_have_independent_state(metrics):
    async def scenario():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def app(scope, receive, send):
            if scope["path"] == "/chat/slow":
                await send({"type": "http.response.start", "status": 200})
                entered.set()
                await release.wait()
                await send({"type": "http.response.body", "body": b"ok"})
            else:
                assert metrics()[2] == 2
                raise RuntimeError("second request failed")

        middleware = traffic.TrafficMiddleware(app)
        slow = asyncio.create_task(middleware(http("/chat/slow"), AsyncMock(), AsyncMock()))
        try:
            await asyncio.sleep(0)
            assert entered.is_set(), "The application did not start handling the request"
            with pytest.raises(RuntimeError, match="second request failed"):
                await middleware(http("/chat/fast"), AsyncMock(), AsyncMock())
            assert metrics()[:4] == (2, 1, 1, 1)
        finally:
            release.set()
            await slow
        assert metrics()[:4] == (2, 1, 0, 2)

    asyncio.run(scenario())
