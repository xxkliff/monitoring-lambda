import json
import logging
import sys
from asyncio import CancelledError
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from time import monotonic
from typing import Literal
from uuid import uuid4

from opentelemetry import trace
from starlette.exceptions import HTTPException

event_logger = logging.getLogger("mai_agent.events")
event_logger.propagate = False

_EVENT_FIELDS = {
    "action",
    "attempt",
    "duration_ms",
    "error_code",
    "fallback",
    "has_image",
    "http_status",
    "outcome",
    "stop_reason",
    "tool_kind",
    "tool_number",
    "tool_status",
}


@dataclass
class MessageContext:
    channel: Literal["web", "telegram"]
    request_id: str = field(default_factory=lambda: uuid4().hex)
    conversation_id: str | None = None


@dataclass
class Operation:
    error_code: str | None = None
    http_status: int | None = None
    stop_reason: str | None = None


_message_context: ContextVar[MessageContext | None] = ContextVar(
    "message_log_context", default=None
)


class JsonEventFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "schema_version": 1,
                "service": "mai-agent-backend",
                "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(
                    timespec="milliseconds"
                ),
                "level": record.levelname,
                **record.event_fields,
            },
            separators=(",", ":"),
        )


def configure_event_logging() -> None:
    if event_logger.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonEventFormatter())
    event_logger.addHandler(handler)
    event_logger.setLevel(logging.INFO)


def bind_conversation(session_id: str) -> None:
    context = _message_context.get()
    if context is not None:
        context.conversation_id = sha256(
            f"mai-agent-conversation:{session_id}".encode()
        ).hexdigest()[:32]


def log_event(event: str, level: int = logging.INFO, **fields: str | float | bool | None) -> None:
    event_fields = {
        key: value for key, value in fields.items() if key in _EVENT_FIELDS and value is not None
    }
    context = _message_context.get()
    if context is not None:
        event_fields.update(channel=context.channel, request_id=context.request_id)
        if context.conversation_id is not None:
            event_fields["conversation_id"] = context.conversation_id
    span = trace.get_current_span().get_span_context()
    if span.is_valid:
        event_fields.update(trace_id=f"{span.trace_id:032x}", span_id=f"{span.span_id:016x}")
    event_logger.log(level, event, extra={"event_fields": {"event": event, **event_fields}})


@contextmanager
def log_operation(event: str, **fields: str | bool) -> Iterator[Operation]:
    operation = Operation()
    start = monotonic()
    log_event(f"{event}.started", **fields)
    try:
        yield operation
    except CancelledError:
        operation.error_code = "cancelled"
        raise
    except HTTPException as exc:
        operation.http_status = exc.status_code
        operation.error_code = operation.error_code or "http_error"
        raise
    except Exception as exc:
        if operation.error_code is None:
            timeout = isinstance(exc, TimeoutError) or isinstance(exc.__cause__, TimeoutError)
            operation.error_code = "timeout" if timeout else "internal_error"
        raise
    finally:
        log_event(
            f"{event}.finished",
            logging.WARNING if operation.error_code else logging.INFO,
            **fields,
            duration_ms=round((monotonic() - start) * 1000, 2),
            outcome="error" if operation.error_code else "ok",
            error_code=operation.error_code,
            http_status=operation.http_status,
            stop_reason=operation.stop_reason,
        )


@contextmanager
def log_message(
    channel: Literal["web", "telegram"], *, has_image: bool, session_id: str | None = None
) -> Iterator[Operation]:
    token = _message_context.set(MessageContext(channel))
    try:
        if session_id is not None:
            bind_conversation(session_id)
        with log_operation("message", has_image=has_image) as operation:
            yield operation
    finally:
        _message_context.reset(token)
