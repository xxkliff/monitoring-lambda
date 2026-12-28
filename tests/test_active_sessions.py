import asyncio
from unittest.mock import patch

import pytest
from prometheus_client import CollectorRegistry, Gauge

from app import active_sessions as active


@pytest.fixture
def tracker(monkeypatch):
    registry = CollectorRegistry()
    gauge = Gauge("mai_active_sessions", "Active", ["channel"], registry=registry)
    monkeypatch.setattr(active, "ACTIVE_SESSIONS", gauge)
    return active.ActiveSessionTracker("web", ttl=10, max_sessions=2), registry


@pytest.mark.parametrize("opts", [
    {"channel": "unknown"}, {"ttl": 0}, {"ttl": float("nan")}, {"ttl": float("inf")},
    {"ttl": True}, {"max_sessions": True}, {"max_sessions": 0},
])
def test_invalid_options(opts):
    with pytest.raises(ValueError):
        active.ActiveSessionTracker(**({"channel": "web"} | opts))


def test_refresh_and_expiry(tracker):
    web, registry = tracker
    def online():
        return registry.get_sample_value("mai_active_sessions", {"channel": "web"})

    with patch.object(active, "monotonic") as now:
        now.return_value = 0
        assert online() == 0
        web.touch("a")
        web.touch("b")
        now.return_value = 5
        web.touch("a")
        assert online() == 2
        now.return_value = 10
        assert web.count() == online() == 1
        assert list(web.sessions) == ["a"]
        now.return_value = 15
        web.cleanup()
        assert online() == 0


def test_eviction_and_removal(tracker):
    web, registry = tracker
    telegram = active.ActiveSessionTracker("telegram")
    telegram.touch("a")
    for key in ("a", "b", "a", "c"):
        web.touch(key)
    assert list(web.sessions) == ["a", "c"]
    web.remove("a")
    web.remove("a")
    assert web.count() == 1
    assert registry.get_sample_value("mai_active_sessions", {"channel": "telegram"}) == 1


def test_idle_cleanup_and_cancellation(tracker):
    web, registry = tracker
    async def run():
        with patch.object(active, "monotonic", return_value=0):
            web.touch("a")
        with patch.object(active, "monotonic", return_value=10):
            with patch.object(active.asyncio, "sleep", side_effect=[None, asyncio.CancelledError]):
                with pytest.raises(asyncio.CancelledError):
                    await active.cleanup_loop([web])
        assert registry.get_sample_value("mai_active_sessions", {"channel": "web"}) == 0
    asyncio.run(run())
