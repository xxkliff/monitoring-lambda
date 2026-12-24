import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

import app
from app import hermes_client as hc, metrics, session_budgets
from app.config import get_settings
from app.db import SessionLocal
from app.detectors import token_budget
from app.models import AgentSession
from app.session_budgets import BudgetExceeded, SessionBudgets
from app.event_logging import Operation
from app.telegram_service import TelegramService


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    for key, value in dict(token_request_limit=10, token_window_limit=20,
                           token_session_limit=40, token_window_seconds=60).items():
        monkeypatch.setattr(get_settings(), key, value)
    monkeypatch.setattr(hc.hermes_manager, "budgets", SessionBudgets())


def make_session(total=0, channel="web"):
    sid = uuid4()
    with SessionLocal.begin() as db:
        db.add(AgentSession(id=sid, source=channel, total_tokens=total,
                            external_id="42" if channel == "telegram" else None,
                            hermes_session_id=str(sid)))
    return sid


def total(sid):
    with SessionLocal() as db:
        return db.get(AgentSession, sid).total_tokens


def test_detector_boundaries(monkeypatch):
    now = [0]
    monkeypatch.setattr(token_budget, "monotonic", lambda: now[0])
    d = token_budget.TokenBudgetDetector(10, 20, 40)
    assert d.check(7, 3) == set()
    now[0] = 10
    assert d.check(8, 2) == {"window_limit"}
    assert not d.can_request()
    now[0] = 60
    assert d.can_request()
    assert d.window_tokens == 10
    assert d.check(18, 2) == {"request_limit", "window_limit", "session_limit"}
    now[0] = 130
    assert not d.can_request()
    d.reset()
    assert d.can_request()
    with pytest.raises(ValueError):
        d.check(-1, 0)


def test_window_survives_process_reopen_and_expires(monkeypatch):
    now = [0]
    monkeypatch.setattr(token_budget, "monotonic", lambda: now[0])
    monkeypatch.setattr(session_budgets, "monotonic", lambda: now[0])
    sid, other = make_session(), make_session()
    budgets = SessionBudgets()
    blocked = metrics.TOKEN_BLOCKED.labels("window")
    before = blocked._value.get()
    budgets.charge(*budgets.before_request(str(sid)), 19, 1)
    with pytest.raises(BudgetExceeded) as exc:
        budgets.before_request(str(sid))
    assert exc.value.scope == "window"
    assert blocked._value.get() == before + 1
    assert budgets.before_request(str(other))[2].total_tokens == 0
    now[0] = 60
    assert budgets.before_request(str(sid))[2].total_tokens == 20
    assert not budgets.windows


def test_hermes_cumulative_usage_and_persistence(monkeypatch):
    sid = make_session(20)
    manager = hc.HermesClientManager(budgets=SessionBudgets())
    def response(i, o):
        return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(
            input_tokens=i, output_tokens=o))
    connection = SimpleNamespace(prompt=AsyncMock(side_effect=[response(7, 3), response(16, 4)]))
    entry = hc.HermesProcess(None, connection, hc.HermesCallbacks(), "hermes")
    monkeypatch.setattr(manager, "_open", AsyncMock(return_value=entry))
    async def run():
        await manager.prompt(str(sid), "hermes", "first")
        assert total(sid) == 30
        await manager.prompt(str(sid), "hermes", "second")
        assert total(sid) == 40
        manager.budgets = SessionBudgets()
        with pytest.raises(BudgetExceeded) as exc:
            await manager.prompt(str(sid), "hermes", "blocked")
        assert exc.value.scope == "session"
        assert manager._open.await_count == connection.prompt.await_count == 2
    asyncio.run(run())


def test_two_simultaneous_requests_share_one_limit(monkeypatch):
    sid = make_session()
    manager = hc.HermesClientManager(budgets=SessionBudgets())

    async def reply(**kwargs):
        await asyncio.sleep(0)
        return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(
            input_tokens=18, output_tokens=2))

    connection = SimpleNamespace(prompt=AsyncMock(side_effect=reply))
    entry = hc.HermesProcess(None, connection, hc.HermesCallbacks(), "hermes")
    monkeypatch.setattr(manager, "_open", AsyncMock(return_value=entry))

    async def run():
        results = await asyncio.gather(
            manager.prompt(str(sid), "hermes", "first"),
            manager.prompt(str(sid), "hermes", "second"),
            return_exceptions=True,
        )
        assert sum(isinstance(r, BudgetExceeded) for r in results) == 1
        assert connection.prompt.await_count == 1
        assert total(sid) == 20
    asyncio.run(run())


def test_web_over_budget(client, monkeypatch):
    sid = make_session(40)
    open_process = AsyncMock()
    monkeypatch.setattr(hc.hermes_manager, "_open", open_process)
    response = client.post(f"/chat/sessions/{sid}/messages", json={"content": "ok"})
    assert response.status_code == 429
    assert "Бюджет" in response.json()["detail"]
    open_process.assert_not_awaited()


def test_telegram_new_and_old_charge(monkeypatch):
    sid = make_session(20, "telegram")
    budgets = hc.hermes_manager.budgets
    ticket = budgets.before_request(str(sid))
    budgets.charge(*ticket, 18, 2)
    tg = TelegramService()
    tg._send = AsyncMock()
    monkeypatch.setattr(hc.hermes_manager, "reset_session", AsyncMock(return_value="fresh"))
    async def run():
        await tg._answer_user_message("fake", "42", "ok", Operation())
        assert "Бюджет" in tg._send.await_args.args[-1]
        await tg._new_chat("fake", "42")
        budgets.charge(*ticket, 10, 2)
        assert total(sid) == 0
        assert budgets.before_request(str(sid))[2].window_tokens == 0
    asyncio.run(run())


def test_migration_existing_chat():
    script = ScriptDirectory(str(Path(app.__file__).resolve().parents[1] / "alembic"))
    revision = script.get_revision("0016_token_budget")
    assert revision.down_revision == "0015_session_moderation"
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE agent_sessions (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO agent_sessions VALUES (1)")
        with Operations.context(MigrationContext.configure(conn)):
            revision.module.upgrade()
            assert conn.exec_driver_sql("SELECT total_tokens FROM agent_sessions").scalar() == 0
            revision.module.downgrade()
            assert conn.exec_driver_sql("SELECT id FROM agent_sessions").scalar() == 1
