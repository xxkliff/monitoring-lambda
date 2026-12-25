"""Проверка повторов и событий ACP без подключения к модели."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import acp
import pytest
from prometheus_client import REGISTRY

from app import hermes_client as hc
from app.detectors.tool_loop import ToolLoopDetector


def value(name):
    return REGISTRY.get_sample_value("mai_tool_" + name)


def test_order_and_single_event_per_sequence():
    detector = ToolLoopDetector()
    a = {"nested": {"ключ": 1, "other": 2}}
    b = {"nested": {"other": 2, "ключ": 1}}
    assert [detector.check("sql", x) for x in (a, b, b, a, b, a)] == [False] * 4 + [True, False]
    assert detector.total_calls == 6
    assert not detector.check("sql", {"nested": 2})
    assert detector.repeat_count == 1
    assert not detector.check("search", {"nested": 2})
    assert detector.repeat_count == 1


def test_hidden_input_breaks_series_and_reset_preserves_limits():
    detector = ToolLoopDetector(2, 8)
    assert not detector.check("sql", {})
    assert detector.check("sql", {})
    assert not detector.check("sql", None)
    assert not detector.triggered and detector.repeat_count == 0
    assert not detector.check("sql", {})
    assert detector.check("sql", {})
    detector.reset()
    assert detector.total_calls == detector.repeat_count == 0
    assert detector.last_tool is detector.last_args_hash is None
    assert (detector.repeat_limit, detector.total_limit) == (2, 8)


@pytest.mark.parametrize("limits", [(0, 5), (2, -1)])
def test_invalid_limits(limits):
    with pytest.raises(ValueError):
        ToolLoopDetector(*limits)


def test_acp_unique_starts_updates_and_turn_limits():
    async def run():
        callbacks = hc.HermesCallbacks()
        send = callbacks.session_update
        start = acp.start_tool_call("0", "sql", raw_input={"q": "test"})
        names = ("calls_total", "loops_total", "errors_total", "limit_hits_total",
                 "calls_per_turn_count", "calls_per_turn_sum")
        before = [value(n) for n in names]
        await send("sid", start)
        callbacks.begin_prompt("sid")
        callbacks.replaying = True
        await send("sid", acp.start_tool_call("history", "sql", raw_input={}))
        callbacks.replaying = False
        await send("other", acp.start_tool_call("foreign", "sql", raw_input={}))
        await send("sid", acp.update_tool_call("unknown", status="failed"))
        for i in range(21):
            call = acp.start_tool_call(str(i), "sql", raw_input={"q": "test"})
            await send("sid", call)
            await send("sid", call)
            for _ in range(2):
                await send("sid", acp.update_tool_call(
                    str(i), status="failed" if i == 0 else "completed"
                ))
        callbacks.end_prompt()
        await send("sid", start)
        assert [value(n) - old for n, old in zip(names, before)] == [21, 1, 1, 1, 1, 21]
    asyncio.run(run())


def test_prompt_lifecycle(monkeypatch):
    async def run():
        manager = hc.HermesClientManager()
        callbacks = hc.HermesCallbacks()
        async def prompt(**kwargs):
            for n in range(4):
                await callbacks.session_update(
                    "sid", acp.start_tool_call(str(n), "sql", raw_input={"q": 123})
                )
            if kwargs["prompt"][0].text == "fail":
                raise TimeoutError()
            return SimpleNamespace(stop_reason="end_turn")

        entry = hc.HermesProcess(None, SimpleNamespace(prompt=prompt), callbacks, "sid")
        monkeypatch.setattr(manager, "_open", AsyncMock(return_value=entry))
        monkeypatch.setattr(manager, "_close_unlocked", AsyncMock())
        loops, calls = value("loops_total"), value("calls_total")
        await manager.prompt("app", "sid", "first")
        await manager.prompt("app", "sid", "second")
        with pytest.raises(hc.HermesUnavailableError):
            await manager.prompt("app", "sid", "fail")
        assert value("loops_total") == loops
        assert value("calls_total") == calls + 12
        assert callbacks.tool_loop.total_calls == 0
        assert callbacks._turn_session is None and not callbacks._tool_calls
    asyncio.run(run())


@pytest.mark.parametrize("count,fail", [(7, False), (30, False), (7, True)])
def test_guard_cancels_only_current_turn(monkeypatch, count, fail):
    async def run():
        manager = hc.HermesClientManager()
        callbacks = hc.HermesCallbacks()
        done = asyncio.Event()

        async def prompt(**kwargs):
            for i in range(count):
                await callbacks.session_update("sid", acp.start_tool_call(
                    str(i), "lookup", raw_input={"id": i if count == 30 else 1}))
                if i < count - 1:
                    assert not callbacks.stop_requested.is_set()
            await done.wait()
            return SimpleNamespace(stop_reason="cancelled")

        async def cancel(session_id):
            assert session_id == "sid"
            if fail:
                raise OSError()
            done.set()

        conn = SimpleNamespace(prompt=prompt, cancel=AsyncMock(side_effect=cancel))
        entry = hc.HermesProcess(None, conn, callbacks, "sid")
        monkeypatch.setattr(manager, "_open", AsyncMock(return_value=entry))
        monkeypatch.setattr(manager, "_close_unlocked", AsyncMock())
        with pytest.raises(hc.ToolLimitReached):
            await asyncio.wait_for(manager.prompt("app", "sid", "request"), 2)
        conn.cancel.assert_awaited_once()
        assert manager._close_unlocked.await_count == int(fail)
        conn.prompt = AsyncMock(return_value=SimpleNamespace(stop_reason="end_turn"))
        await manager.prompt("app", "sid", "next")
        assert not callbacks.stop_requested.is_set()

    asyncio.run(run())
