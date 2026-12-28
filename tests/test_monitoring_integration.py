"""Exercise both chat entry points with test sessions, mock Telegram and mock Hermes."""
import asyncio
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from prometheus_client import REGISTRY

from app.active_sessions import trackers
from app.db import SessionLocal
from app.models import AgentSession
from app.hermes_client import hermes_manager
from app.main import app
from app.event_logging import Operation
from app.telegram_service import TelegramService


def test_message_bursts_and_http_metrics():
    async def run():
        sid = uuid4()
        tg_sid = uuid4()
        with SessionLocal.begin() as db:
            db.add(AgentSession(id=sid, source="web", hermes_session_id="test"))
            db.add(AgentSession(id=tg_sid, source="telegram", hermes_session_id="tg"))
        telegram = TelegramService()
        telegram._ensure_session = AsyncMock(return_value=(str(tg_sid), "tg"))
        telegram._send = AsyncMock()

        def count(channel):
            return REGISTRY.get_sample_value("mai_spam_events_total", {"channel": channel})

        channels = ("web", "telegram")
        baseline = [count(c) for c in channels]
        def timings(name):
            return REGISTRY.get_sample_value("mai_detector_duration_seconds_count", {"detector": name})

        before = {name: timings(name) for name in ("SpamDetector", "ModerationManager")}
        requests = REGISTRY.get_sample_value("mai_http_requests_total")
        async def reply(session_id, hermes_id, *args, **kwargs):
            return "ok", hermes_id

        with patch.object(
            hermes_manager, "prompt", AsyncMock(side_effect=reply)
        ) as prompt:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                for n in range(1, 12):
                    r = await client.post(f"/chat/sessions/{sid}/messages", json={"content": "demo"})
                    assert r.status_code == 200
                    assert ("Предупреждение" in r.json()["content"]) == (n == 10)
                    await telegram._answer_user_message("fake", "test", "demo", Operation())
                    assert ("Предупреждение" in telegram._send.await_args.args[-1]) == (n == 10)
                    assert [count(c) for c in channels] == [b + int(n >= 10) for b in baseline]
                assert prompt.await_count == 22
                for _ in range(9):
                    await client.post(f"/chat/sessions/{sid}/messages", json={"content": "demo"})
                    await telegram._answer_user_message("fake", "test", "demo", Operation())
                assert prompt.await_count == 40
                r = await client.post(f"/chat/sessions/{sid}/messages", json={"content": "demo"})
                assert r.status_code == 429 and 1 <= int(r.headers["Retry-After"]) <= 60
                op = Operation()
                await telegram._answer_user_message("fake", "test", "demo", op)
                assert op.error_code == "rate_limited"
                assert prompt.await_count == 40
                assert [count(c) for c in channels] == [b + 1 for b in baseline]
                with patch.dict("os.environ", METRICS_TOKEN="x"*40):
                    report = await client.get("/metrics", headers={"Authorization": "Bearer " + "x"*40})
                assert report.status_code == 200
                for channel, identifier in (("web", sid), ("telegram", tg_sid)):
                    assert str(identifier) in trackers[channel].sessions
                    assert f'mai_active_sessions{{channel="{channel}"}}' in report.text
                    assert str(identifier) not in report.text
                for name, initial in before.items():
                    assert timings(name) == initial + 42
                    assert f'mai_detector_duration_seconds_count{{detector="{name}"}}' in report.text
                assert "mai_spam_events_total" in report.text and str(sid) not in report.text
                assert REGISTRY.get_sample_value("mai_http_requests_total") == requests + 21
                assert REGISTRY.get_sample_value("mai_http_requests_in_progress") == 0
                assert (await client.delete(f"/chat/sessions/{sid}")).status_code == 204
                assert str(sid) not in trackers["web"].sessions

    asyncio.run(run())