"""Run with TEST_REDIS_URL pointing to an isolated Redis, never the application DB."""
import asyncio
import os
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError

from app import active_sessions, session_budgets
from app.db import SessionLocal
from app.detectors.spam import SpamDetector
from app.models import AgentSession
from app.state_store import SharedStateStore


def test_graceful_fallback_and_cooldown():
    async def run():
        client = AsyncMock()
        client.eval.side_effect = ConnectionError("offline")
        store = SharedStateStore(client=client)
        detector = SpamDetector(limit=2, capacity=3, store=store)
        assert await detector.record_shared("s") == (False, 0)
        assert await detector.record_shared("s") == (True, 0)
        assert await detector.record_shared("s") == (False, 0)
        assert (await detector.record_shared("s"))[1] >= 1
        assert client.eval.await_count == 1
        await store.close()
        client.aclose.assert_awaited_once()
    asyncio.run(run())


def test_disabled_store():
    async def run():
        store = SharedStateStore(url="")
        assert await store.touch_active_session("web", "s") is None
        assert await store.record_token_window("s", 10) is None
    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="requires isolated Redis")
def test_two_redis_clients(monkeypatch):
    async def run():
        a, b = [SharedStateStore(url=os.environ["TEST_REDIS_URL"]) for _ in range(2)]
        key = uuid4().hex
        try:
            replicas = [SpamDetector(limit=3, capacity=5, store=s) for s in (a, b)]
            results = await asyncio.gather(*(replicas[i % 2].record_shared(key) for i in range(30)))
            assert sum(crossed for crossed, _ in results) == 1
            assert sum(delay > 0 for _, delay in results) == 25
            assert await a.touch_active_session(key, "a", ttl=60, now=100) == 1
            assert await b.touch_active_session(key, "b", ttl=60, now=110) == 2
            assert await a.touch_active_session(key, "c", ttl=60, now=165) == 2
            assert await b.touch_active_session(key, "c", ttl=60, now=165, action="remove") == 1
            assert await a.touch_active_session(key, "", ttl=60, now=170, action="cleanup") == 0
            assert await a.record_token_window(key, 1000, now=100) == 1000
            assert await b.record_token_window(key, 2500, now=120) == 3500
            assert await a.record_token_window(key, 500, now=165) == 3000
            assert await b.record_token_window(key, 0, now=225) == 0

            monkeypatch.setattr(active_sessions, "shared_state", a)
            tracker = active_sessions.ActiveSessionTracker("web")
            tracker.channel = key
            await tracker.update("touch", "demo")
            assert await b.touch_active_session(key, "", action="cleanup", ttl=300) == 1
            await tracker.update("remove", "demo")

            sid = uuid4()
            with SessionLocal.begin() as db:
                db.add(AgentSession(id=sid, source="web", hermes_session_id="test"))
            monkeypatch.setattr(session_budgets, "shared_state", a)
            first = session_budgets.SessionBudgets()
            ticket = await first.admit(str(sid))
            limit = ticket[2].window_limit
            await first.settle(*ticket, limit, 0)
            monkeypatch.setattr(session_budgets, "shared_state", b)
            with pytest.raises(session_budgets.BudgetExceeded) as exc:
                await session_budgets.SessionBudgets().admit(str(sid))
            assert exc.value.scope == "window"
        finally:
            await asyncio.gather(a.close(), b.close())
    asyncio.run(run())
