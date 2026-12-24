import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app import metrics
from app.db import SessionLocal
from app.detectors.moderation_manager import Decision, ModerationManager
from app.detectors.profanity import ProfanityDetector
from app.detectors.warn_counter import WarnCounter
from app.hermes_client import hermes_manager
from app.models import AgentSession
from app.event_logging import Operation
from app.telegram_service import TelegramService


def make_session(score=0):
    sid = uuid4()
    with SessionLocal.begin() as db:
        db.add(AgentSession(id=sid, source="web", hermes_session_id=str(sid),
                            moderation_score=score))
    return sid


def score(sid):
    with SessionLocal() as db:
        return db.get(AgentSession, sid).moderation_score


@pytest.fixture(autouse=True)
def fake_services(monkeypatch):
    monkeypatch.setattr(metrics, "detector", ProfanityDetector({"тест"}))
    monkeypatch.setattr(metrics, "ask_mai", AsyncMock(return_value=[]))
    monkeypatch.setattr(hermes_manager, "close_session", AsyncMock())


def test_counter():
    c = WarnCounter()
    assert c.check_status() == "allow"
    c.add_points(3)
    assert c.check_status() == "warn"
    c.warned = True
    c.add_points(1)
    assert c.check_status() == "allow"
    c.add_points(3)
    assert c.check_status() == "terminate"
    c.add_points(2)
    assert c.score == 7
    c.reset()
    assert c == WarnCounter()


@pytest.mark.parametrize("points", [-1, 0, True, 0.5])
def test_invalid_points(points):
    with pytest.raises(ValueError):
        WarnCounter().add_points(points)


def test_web_thresholds_and_isolation(client, monkeypatch):
    first, other = make_session(), make_session()
    prompt = AsyncMock(return_value=("ok", None))
    monkeypatch.setattr(hermes_manager, "prompt", prompt)
    counter = metrics.ACTIONS.labels("web", "terminate")
    before = counter._value.get()
    for n in range(1, 7):
        response = client.post(f"/chat/sessions/{first}/messages", json={"content": "Тест тест!"})
        assert response.status_code == (200 if n < 5 else 403)
        assert ("Предупреждение" in response.text) == (n == 3)
    assert prompt.await_count == 4
    assert score(first) == 5
    assert counter._value.get() == before + 1
    hermes_manager.close_session.assert_awaited_once_with(str(first))
    assert client.post(f"/chat/sessions/{other}/messages", json={"content": "ok"}).status_code == 200
    assert score(other) == 0
    metrics.ask_mai.assert_not_awaited()


def test_background_warning_and_termination():
    async def run():
        sid = make_session(2)
        manager = ModerationManager()
        metrics.ask_mai.return_value = [0]
        async def send(text):
            decision = await manager.check("web", str(sid), text)
            await asyncio.gather(*metrics._pending)
            return decision.action

        assert await send("новое") == "allow"
        assert score(sid) == 3
        assert await send("ok") == "warn"
        assert await send("новое") == "allow"
        assert score(sid) == 4
        assert await send("другое") == "allow"
        assert score(sid) == 5
        assert await ModerationManager().check("web", str(sid), "ok") == Decision("terminate", 5)
        assert metrics.ask_mai.await_count == 2
        hermes_manager.close_session.assert_awaited_once_with(str(sid))
    asyncio.run(run())


def test_no_penalty_on_failure_or_ambiguity():
    async def run():
        sid = make_session()
        metrics.ask_mai.side_effect = TimeoutError
        metrics.detector.ambiguous.add("спорное")
        for text in ["спорное", "ошибка"]:
            await ModerationManager().check("web", str(sid), text)
            await asyncio.gather(*metrics._pending)
        assert score(sid) == 0
        assert metrics.ask_mai.await_count == 1
    asyncio.run(run())


def test_telegram_new_and_stale_model_result(monkeypatch):
    async def run():
        tg = TelegramService()
        tg._send = AsyncMock()
        monkeypatch.setattr(hermes_manager, "start_session", AsyncMock(return_value="old"))
        monkeypatch.setattr(hermes_manager, "reset_session", AsyncMock(side_effect=["new", "last"]))
        monkeypatch.setattr(hermes_manager, "prompt", AsyncMock(return_value=("ok", None)))
        for _ in range(5):
            await tg._answer_user_message("fake", "42", "тест", Operation())
        assert "закрыт" in tg._send.await_args.args[-1]
        assert hermes_manager.prompt.await_count == 4
        await tg._new_chat("fake", "42")
        gate = asyncio.Event()

        async def late(*args, **kwargs):
            await gate.wait()
            return [0]

        metrics.ask_mai.side_effect = late
        await tg._answer_user_message("fake", "42", "новое", Operation())
        await tg._new_chat("fake", "42")
        gate.set()
        await asyncio.gather(*metrics._pending)
        with SessionLocal() as db:
            row = tg._find_session(db, "42")
            assert row.moderation_score == 0 and not row.moderation_warned
            assert row.moderation_epoch == 2
        await tg._answer_user_message("fake", "42", "ok", Operation())
        assert tg._send.await_args.args[-1] == "ok"
    asyncio.run(run())


def test_upgrade_existing_session():
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    import app

    scripts = ScriptDirectory(str(Path(app.__file__).resolve().parents[1] / "alembic"))
    revision = scripts.get_revision("0015_session_moderation")
    assert revision.down_revision == "0014_drop_external_data"
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE agent_sessions (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO agent_sessions VALUES (1)")
        with Operations.context(MigrationContext.configure(conn)):
            revision.module.upgrade()
            row = conn.exec_driver_sql(
                "SELECT id, moderation_score, moderation_warned, moderation_epoch FROM agent_sessions"
            ).one()
            assert tuple(row) == (1, 0, 0, 0)
            revision.module.downgrade()
            assert tuple(conn.exec_driver_sql("SELECT * FROM agent_sessions").one()) == (1,)
