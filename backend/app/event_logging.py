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
    "detector",
    "severity",
    "points",
    "score",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "limit",
    "repeat_count",
    "incident_id",
    "threshold",
    "budget_scope",
    "total_calls",
    "message_count",
    "window_seconds",
}

_SEVERITY_LEVELS = {
    "low": logging.INFO,
    "medium": logging.WARNING,
    "high": logging.ERROR,
    "critical": logging.CRITICAL,
}

_INCIDENT_DETECTORS = {
    "security.spam.detected": "spam",
    "security.profanity.detected": "profanity",
    "security.session.warned": "moderation",
    "security.session.terminated": "moderation",
    "agent.tool_loop.detected": "tool_loop",
    "agent.tool_limit.reached": "tool_loop",
    "agent.token_budget.exceeded": "token_budget",
    "agent.request.blocked": "token_budget",
}

_NUMERIC_FIELDS = {
    "points",
    "score",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "limit",
    "threshold",
    "repeat_count",
    "total_calls",
    "message_count",
    "window_seconds",
}

_BUDGET_SCOPES = {
    "request",
    "window",
    "session",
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


_CODES = {
    "outcome": {"ok", "error"},
    "tool_status": {"completed", "failed"},
    "tool_kind": {"read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch_mode", "other"},
    "action": {"start", "restore"},
    "stop_reason": {"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"},
    "budget_scope": _BUDGET_SCOPES,
    "severity": set(_SEVERITY_LEVELS),
    "detector": set(_INCIDENT_DETECTORS.values()),
    "error_code": set(("api_error poll_error invalid_incident timeout internal_error http_error "
                       "cancelled empty_reply hermes_unavailable image_too_large image_unavailable "
                       "invalid_photo_update prompt_failed rate_limited session_terminated "
                       "session_unavailable startup_failed token_budget_exceeded tool_limit "
                       "tool_limit_forced tool_limit_cancelled tool_limit_finished unsupported_image_type").split()),
}
_EVENTS = set(_INCIDENT_DETECTORS) | {
    "incident.validation_failed", "hermes.tool.started", "hermes.tool.finished",
    "telegram.polling.disabled", "telegram.update.failed", "telegram.update.dropped",
    "telegram.polling.failed",
} | {f"{op}.{state}" for op in ("hermes.session", "hermes.prompt", "message")
     for state in ("started", "finished")}


def _safe_field(key, value):
    if key in _CODES:
        return isinstance(value, str) and value in _CODES[key]
    if key == "incident_id":
        return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)
    if key in {"fallback", "has_image"}:
        return isinstance(value, bool)
    return type(value) in (int, float) and 0 <= value < float("inf")


def log_event(event: str, level: int = logging.INFO, **fields: str | float | bool | None) -> None:
    if event not in _EVENTS:
        event = "unknown"
    event_fields = {
        key: value for key, value in fields.items() if key in _EVENT_FIELDS and _safe_field(key, value)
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


def _validate_incident(
    event: str,
    detector: str,
    severity: str,
    fields: dict[str, int | str],
) -> None:
    if not isinstance(event, str) or event not in _INCIDENT_DETECTORS:
        raise ValueError("Unknown incident event")

    if detector != _INCIDENT_DETECTORS[event]:
        raise ValueError("Detector does not match the incident event")

    if not isinstance(severity, str) or severity not in _SEVERITY_LEVELS:
        raise ValueError("Unknown incident severity")

    for key, value in fields.items():
        if key in _NUMERIC_FIELDS:
            if type(value) is not int or value < 0:
                raise ValueError(f"Field '{key}' must be a non-negative integer")
        elif key == "budget_scope":
            if not isinstance(value, str) or value not in _BUDGET_SCOPES:
                raise ValueError("Invalid token budget scope")
        else:
            raise ValueError("Unsupported incident field")


def log_incident(
    event: str,
    detector: str,
    severity: str,
    **fields: int | str,
) -> str:
    _validate_incident(event, detector, severity, fields)

    incident_id = uuid4().hex
    level = _SEVERITY_LEVELS[severity]

    log_event(
        event=event,
        level=level,
        detector=detector,
        severity=severity,
        incident_id=incident_id,
        **fields
    )

    return incident_id


def report_incident(event: str, detector: str, severity: str, **fields: str | int) -> None:
    """Do not interrupt a chat or expose submitted fields on validation failure."""
    try:
        log_incident(event, detector, severity, **fields)
    except (TypeError, ValueError):
        log_event("incident.validation_failed", logging.ERROR, error_code="invalid_incident")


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
