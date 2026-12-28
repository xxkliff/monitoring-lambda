import asyncio
import json
import logging
from contextvars import Context
from io import StringIO
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from acp.schema import (
    AgentMessageChunk,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)
from acp.task import RpcTask, RpcTaskKind
from acp.task.state import InMemoryMessageStateStore
from acp.task.supervisor import TaskSupervisor
from app.event_logging import JsonEventFormatter, event_logger, log_event, log_incident, log_message
from app.hermes_client import (
    HermesCallbacks,
    OrderedNotificationDispatcher,
    hermes_manager,
)
from app.telegram_service import telegram_service
from opentelemetry import trace


@pytest.fixture
def events(monkeypatch):
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonEventFormatter())
    monkeypatch.setattr(event_logger, "handlers", [handler])

    def read_events():
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    return read_events


@pytest.mark.parametrize(
    "severity,level",
    [("low", "INFO"), ("medium", "WARNING"), ("high", "ERROR"), ("critical", "CRITICAL")],
)
def test_incident_metadata(events, severity, level):
    with log_message("web", has_image=False, session_id="test-session"):
        incident_id = log_incident("security.spam.detected", "spam", severity, points=3, score=0)
    start, incident, end = events()
    assert UUID(incident_id).version == 4
    assert incident["incident_id"] == incident_id
    assert incident["level"] == level
    assert incident["severity"] == severity
    assert incident["detector"] == "spam"
    assert incident["points"] == 3 and incident["score"] == 0
    assert start["request_id"] == incident["request_id"] == end["request_id"]
    assert incident["conversation_id"] == start["conversation_id"]


@pytest.mark.parametrize("scope", ["request", "window", "session"])
def test_incident_budget_scope(events, scope):
    log_incident("agent.token_budget.exceeded", "token_budget", "high", budget_scope=scope)
    assert events()[0]["budget_scope"] == scope


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"event": "unknown"}, "Unknown incident event"),
        ({"detector": "spam"}, "Detector does not match the incident event"),
        ({"severity": "unknown"}, "Unknown incident severity"),
        ({"points": -1}, "Field 'points' must be a non-negative integer"),
        ({"score": True}, "Field 'score' must be a non-negative integer"),
        ({"total_tokens": "10"}, "Field 'total_tokens' must be a non-negative integer"),
        ({"limit": 1.5}, "Field 'limit' must be a non-negative integer"),
        ({"budget_scope": "unknown"}, "Invalid token budget scope"),
        ({"incident_id": "fake"}, "Unsupported incident field"),
        ({"level": 20}, "Unsupported incident field"),
        ({"text": "private"}, "Unsupported incident field"),
    ],
)
def test_invalid_incident_is_not_logged(events, changes, expected):
    data = dict(event="agent.token_budget.exceeded", detector="token_budget", severity="high")
    data.update(changes)
    with pytest.raises(ValueError) as error:
        log_incident(**data)
    assert str(error.value) == expected
    assert events() == []


def test_detector_events_match_web_requests(client, events, monkeypatch):
    from unittest.mock import AsyncMock
    from app import metrics
    from app.detectors.profanity import ProfanityDetector
    from app.detectors.spam import SpamDetector

    monkeypatch.setitem(metrics._detectors, "web", SpamDetector(limit=2))
    monkeypatch.setattr(metrics, "detector", ProfanityDetector({"privateword"}))
    monkeypatch.setattr(hermes_manager, "start_session", AsyncMock(return_value="test"))
    monkeypatch.setattr(hermes_manager, "prompt", AsyncMock(return_value=("ok", None)))
    monkeypatch.setattr(hermes_manager, "close_session", AsyncMock())
    sid = client.post("/chat/sessions", json={}).json()["id"]
    # Scores: 1 (profanity), 4 (spam), 5 (profanity), then already closed.
    for text, status in (("privateword", 200), ("ok", 200), ("privateword", 403), ("ok", 403)):
        response = client.post(f"/chat/sessions/{sid}/messages", json={"content": text})
        assert response.status_code == status
    records = events()
    incidents = [r for r in records if "incident_id" in r]
    assert [r["event"] for r in incidents] == [
        "security.profanity.detected", "security.spam.detected", "security.session.warned",
        "security.profanity.detected", "security.session.terminated",
    ]
    assert len({i["incident_id"] for i in incidents}) == 5
    assert [i["score"] for i in incidents] == [1, 4, 4, 5, 5]
    assert len({i["conversation_id"] for i in incidents}) == 1
    assert len({i["request_id"] for i in incidents}) == 3
    assert "privateword" not in str(records) and sid not in str(records)


def test_background_incident_keeps_original_request(events, monkeypatch):
    from unittest.mock import AsyncMock
    from app import metrics
    from app.db import SessionLocal
    from app.models import AgentSession
    from app.detectors.moderation_manager import moderation_manager
    from app.detectors.profanity import ProfanityDetector

    sid = uuid4()
    with SessionLocal.begin() as db:
        db.add(AgentSession(id=sid, source="telegram"))
    monkeypatch.setattr(metrics, "detector", ProfanityDetector(set()))
    monkeypatch.setattr(metrics, "ask_mai", AsyncMock(return_value=[0]))

    async def run():
        with log_message("telegram", has_image=False, session_id=str(sid)):
            await moderation_manager.check("telegram", str(sid), "пример")
        await asyncio.gather(*metrics._pending)

    asyncio.run(run())
    start, end, incident = events()
    assert incident["event"] == "security.profanity.detected"
    assert start["request_id"] == end["request_id"] == incident["request_id"]
    assert incident["conversation_id"] == start["conversation_id"]
    assert "пример" not in str(incident)


def test_incident_retains_prompt_context(events):
    callbacks = HermesCallbacks()
    async def emit():
        for i in range(20):
            tool = ToolCallStart(session_update="tool_call", tool_call_id=str(i),
                                 title="private-title", raw_input={"arg": "private-value"})
            await callbacks.session_update("sid", tool)
            await callbacks.session_update("sid", tool)

    async def run():
        with log_message("telegram", has_image=False, session_id="sid"):
            callbacks.begin_prompt("sid")
            await asyncio.create_task(emit(), context=Context())
            callbacks.end_prompt()

    asyncio.run(run())
    records = events()
    loop, limit = [r for r in records if "incident_id" in r]
    assert loop["event"] == "agent.tool_loop.detected" and loop["repeat_count"] == 5
    assert limit["event"] == "agent.tool_limit.reached" and limit["total_calls"] == 20
    assert loop["request_id"] == limit["request_id"] == records[0]["request_id"]
    assert "private-" not in str(records)


def test_budget_incidents(events, monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import AgentSession
    from app.session_budgets import BudgetExceeded, SessionBudgets

    sid = uuid4()
    with SessionLocal.begin() as db:
        db.add(AgentSession(id=sid, source="web"))
    for key in ("token_request_limit", "token_window_limit", "token_session_limit"):
        monkeypatch.setattr(get_settings(), key, 10)
    budgets = SessionBudgets()
    with log_message("web", has_image=False, session_id=str(sid)):
        budgets.charge(*budgets.before_request(str(sid)), 9, 2)
        with pytest.raises(BudgetExceeded):
            budgets.before_request(str(sid))
    records = [r for r in events() if "incident_id" in r]
    assert [r["event"] for r in records] == ["agent.token_budget.exceeded"] * 3 + [
        "agent.request.blocked"
    ]
    assert [r["budget_scope"] for r in records] == ["request", "session", "window", "session"]
    assert all(r["total_tokens"] == 11 and r["limit"] == 10 for r in records)


def test_invalid_detector_payload_does_not_break_chat(events):
    from app.event_logging import report_incident

    report_incident("security.spam.detected", "spam", "low", points="private-value")
    [record] = events()
    assert record["event"] == "incident.validation_failed"
    assert "private-value" not in str(record)


def install_hermes(monkeypatch, *, prompt_error=None, rendezvous=None):
    async def open_session(session_id, previous_id):
        callbacks = HermesCallbacks()
        hermes_id = previous_id or f"private-hermes-{session_id}"

        async def emit_updates():
            tool = ToolCallStart(
                session_update="tool_call",
                tool_call_id="private-tool-id",
                title="private-tool-title",
                raw_input={"data": "private-tool-arguments"},
                kind="read",
            )
            finished = ToolCallProgress(
                session_update="tool_call_update",
                tool_call_id=tool.tool_call_id,
                status="completed",
                raw_output={"data": "private-tool-output"},
            )
            await callbacks.session_update(hermes_id, tool)
            await callbacks.session_update(hermes_id, finished)
            await callbacks.session_update(hermes_id, finished)
            await callbacks.session_update(
                hermes_id,
                AgentMessageChunk(
                    session_update="agent_message_chunk",
                    content=TextContentBlock(type="text", text="private-answer"),
                ),
            )

        async def prompt(**kwargs):
            if rendezvous is not None:
                await rendezvous()
            if prompt_error is not None:
                raise prompt_error
            await asyncio.create_task(emit_updates(), context=Context())
            return SimpleNamespace(stop_reason="end_turn")

        return SimpleNamespace(
            session_id=hermes_id,
            callbacks=callbacks,
            history=[],
            connection=SimpleNamespace(prompt=prompt),
        )

    monkeypatch.setattr(hermes_manager, "_open", open_session)


def test_web_message_logs_correlated_metadata_only(client, monkeypatch, events):
    install_hermes(monkeypatch)
    session = client.post("/chat/sessions", json={}).json()
    path = f"/chat/sessions/{session['id']}/messages"

    for _ in range(2):
        response = client.post(
            path,
            json={
                "content": "private-prompt",
                "image": {"data": "c2VjcmV0", "mime_type": "image/png"},
            },
        )
        assert response.status_code == 200

    records = events()
    starts = [record for record in records if record["event"] == "message.started"]
    assert len(starts) == 2
    assert len({record["request_id"] for record in starts}) == 2
    assert len({record["conversation_id"] for record in starts}) == 1
    for start in starts:
        related = [
            record for record in records if record["request_id"] == start["request_id"]
        ]
        assert [record["event"] for record in related] == [
            "message.started",
            "hermes.prompt.started",
            "hermes.tool.started",
            "hermes.tool.finished",
            "hermes.prompt.finished",
            "message.finished",
        ]
        assert all(record["channel"] == "web" for record in related)
        assert all(record["schema_version"] == 1 for record in related)
        assert related[0]["has_image"] is True
        assert related[3]["tool_status"] == "completed"
        assert related[4]["duration_ms"] >= 0
        assert related[-1]["outcome"] == "ok"
    output = json.dumps(records)
    assert "private-" not in output
    assert "c2VjcmV0" not in output
    assert session["id"] not in output


def test_hermes_timeout_reaches_the_web_log(client, monkeypatch, events):
    install_hermes(monkeypatch, prompt_error=TimeoutError("private-error"))
    session = client.post("/chat/sessions", json={}).json()
    response = client.post(
        f"/chat/sessions/{session['id']}/messages", json={"content": "private-prompt"}
    )

    assert response.status_code == 503
    started, _, prompt_result, message_result = events()
    assert (
        started["request_id"]
        == prompt_result["request_id"]
        == message_result["request_id"]
    )
    assert prompt_result["error_code"] == "timeout"
    assert message_result["http_status"] == 503
    assert message_result["outcome"] == "error"
    assert "private-" not in json.dumps(events())


def test_telegram_photos_omit_caption_chat_id_and_attachment(
    monkeypatch, events, caplog
):
    install_hermes(monkeypatch)

    async def download(token, file_id):
        return "private-path.jpg", b"private-image"

    async def send(token, chat_id, text):
        assert text == "private-answer"

    monkeypatch.setattr(telegram_service, "_download_file", download)
    monkeypatch.setattr(telegram_service, "_send", send)
    asyncio.run(
        telegram_service._handle_update(
            "private-token",
            {
                "update_id": 8,
                "message": {
                    "chat": {"id": 9876543210},
                    "caption": "private-caption",
                    "photo": [{"file_id": "private-file-id", "file_size": 13}],
                },
            },
        )
    )

    records = events()
    assert len({record["request_id"] for record in records}) == 1
    assert all(record["channel"] == "telegram" for record in records)
    assert records[0]["has_image"] is True
    assert records[-1]["conversation_id"] == records[2]["conversation_id"]
    assert "private-" not in json.dumps(records)
    assert "private-" not in caplog.text
    assert "9876543210" not in json.dumps(records)


def test_parallel_acp_updates_preserve_message_and_trace_context(monkeypatch, events):
    monkeypatch.setattr(hermes_manager, "budgets", None)
    async def scenario():
        both_started = asyncio.Event()
        waiting = 0

        async def rendezvous():
            nonlocal waiting
            waiting += 1
            if waiting == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=2)

        install_hermes(monkeypatch, rendezvous=rendezvous)

        async def turn(channel, trace_id):
            span = trace.NonRecordingSpan(
                trace.SpanContext(
                    trace_id=trace_id,
                    span_id=trace_id,
                    is_remote=False,
                )
            )
            session_id = str(uuid4())
            with (
                trace.use_span(span),
                log_message(channel, has_image=False, session_id=session_id),
            ):
                await hermes_manager.prompt(
                    session_id, "private-hermes-id", "private-prompt"
                )

        await asyncio.gather(turn("web", 1), turn("telegram", 2))

    asyncio.run(scenario())
    records = events()
    ids = {
        record["channel"]: record["request_id"]
        for record in records
        if record["event"] == "message.started"
    }
    assert ids["web"] != ids["telegram"]
    for channel, trace_id in (("web", 1), ("telegram", 2)):
        related = [record for record in records if record["request_id"] == ids[channel]]
        assert len(related) == 6
        assert {record["channel"] for record in related} == {channel}
        assert {record["trace_id"] for record in related} == {f"{trace_id:032x}"}
        assert {record["span_id"] for record in related} == {f"{trace_id:016x}"}


def test_history_replay_does_not_generate_new_tool_events(events):
    callbacks = HermesCallbacks()
    tool = ToolCallStart(
        session_update="tool_call", tool_call_id="tool-1", title="read"
    )
    with log_message("web", has_image=False):
        callbacks.begin_prompt()
        callbacks.replaying = True
        asyncio.run(callbacks.session_update("hermes-session", tool))
        callbacks.end_prompt()

    assert [record["event"] for record in events()] == [
        "message.started",
        "message.finished",
    ]


def test_logger_only_outputs_allowed_fields(events):
    log_event(
        "test.event", outcome="ok", prompt="private-prompt", service="other-service"
    )
    [record] = events()

    assert record["outcome"] == "ok"
    assert record["service"] == "mai-agent-backend"
    assert "prompt" not in record


def test_prompt_waits_for_queued_acp_notifications(monkeypatch, events):
    monkeypatch.setattr(hermes_manager, "budgets", None)
    async def scenario():
        callbacks = HermesCallbacks()

        async def handle_request(message):
            pytest.fail("Unexpected ACP request")

        async def handle_notification(message):
            await asyncio.sleep(0)
            await callbacks.session_update(
                "hermes-id",
                AgentMessageChunk(
                    session_update="agent_message_chunk",
                    content=TextContentBlock(type="text", text="queued answer"),
                ),
            )

        async def prompt(**kwargs):
            await callbacks.incoming.publish(RpcTask(RpcTaskKind.NOTIFICATION, {}))
            return SimpleNamespace(stop_reason="end_turn")

        async def open_session(session_id, previous_id):
            return SimpleNamespace(
                session_id="hermes-id",
                callbacks=callbacks,
                history=[],
                connection=SimpleNamespace(prompt=prompt),
            )

        monkeypatch.setattr(hermes_manager, "_open", open_session)
        supervisor = TaskSupervisor(source="test")
        dispatcher = OrderedNotificationDispatcher(
            callbacks.incoming,
            supervisor,
            InMemoryMessageStateStore(),
            handle_request,
            handle_notification,
        )
        dispatcher.start()
        try:
            with log_message("web", has_image=False):
                answer, _ = await hermes_manager.prompt(
                    "app-id", "hermes-id", "test prompt"
                )
            assert answer == "queued answer"
        finally:
            await dispatcher.stop()
            await supervisor.shutdown()

    asyncio.run(scenario())
    assert (
        next(
            record for record in events() if record["event"] == "hermes.prompt.finished"
        )["outcome"]
        == "ok"
    )


def test_unsafe_values_in_allowed_fields_are_omitted(events):
    log_event("name@example.invalid", error_code="name@example.invalid", action="Bearer hidden",
              tool_kind="private-value", total_tokens="sensitive", outcome="ok")
    record = events()[0]
    assert record["event"] == "unknown"
    assert record["outcome"] == "ok"
    assert not set(record).intersection({"action", "error_code", "tool_kind", "total_tokens"})
