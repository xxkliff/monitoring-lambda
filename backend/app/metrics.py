import asyncio
from functools import partial

from app.detectors.profanity import ask_mai, detector
from prometheus_client import Counter, Histogram

from app.detectors.spam import SpamDetector

TOOL_STOPS = Counter("mai_tool_stops_total", "Turns stopped by tool limits", ["reason", "outcome"])
for reason in ("repeat", "total"):
    for outcome in ("cancelled", "forced", "finished"):
        TOOL_STOPS.labels(reason, outcome)

TOOL_CALLS = Counter("mai_tool_calls_total", "Unique tool calls started during live turns")
TOOL_ERRORS = Counter("mai_tool_errors_total", "Tool calls reported as failed by ACP")
TOOL_LOOPS = Counter("mai_tool_loops_total", "Repeated calls crossing the consecutive threshold")
TOOL_LIMIT = Counter("mai_tool_limit_hits_total", "Turns reaching the total tool call threshold")
TOOL_CALLS_PER_TURN = Histogram(
    "mai_tool_calls_per_turn", "Tool calls per prompt, including interrupted turns",
    buckets=(0, 1, 2, 3, 5, 10, 15, 20, 30, 50, 100),
)

SPAM_EVENTS = Counter(
    "mai_spam_events_total",
    "Session message bursts crossing the spam threshold",
    ["channel"],
)
RATE_LIMITED = Counter(
    "mai_messages_rate_limited_total", "Messages rejected before Hermes", ["channel"]
)
SESSIONS_CREATED = Counter(
    "mai_sessions_created_total", "New chat sessions created per channel", ["channel"]
)
_detectors = {channel: SpamDetector(capacity=20) for channel in ("web", "telegram")}
for _channel in _detectors:
    SPAM_EVENTS.labels(channel=_channel)
    RATE_LIMITED.labels(channel=_channel)
    SESSIONS_CREATED.labels(channel=_channel)


async def record_message(channel: str, session_id: str) -> tuple[bool, int]:
    crossed, retry_after = await _detectors[channel].record_shared(session_id)
    if crossed:
        SPAM_EVENTS.labels(channel=channel).inc()
    if retry_after:
        RATE_LIMITED.labels(channel=channel).inc()
    return crossed, retry_after


TOKEN_EXCEEDED = Counter(
    "mai_token_budget_exceeded_total", "Hermes token budget incidents", ["scope"]
)
TOKEN_BLOCKED = Counter(
    "mai_token_requests_blocked_total", "Hermes requests denied by token budget", ["scope"]
)
TOKENS_PER_TURN = Histogram(
    "mai_tokens_per_turn", "Input and output tokens reported per Hermes turn",
    buckets=(100, 1000, 5000, 10000, 25000, 50000, 75000, 100000, 200000, 500000),
)
for _scope in ("request", "window", "session"):
    TOKEN_EXCEEDED.labels(scope=_scope)
    if _scope != "request":
        TOKEN_BLOCKED.labels(scope=_scope)


LLM_TOKENS = Counter(
    "llm_tokens_total",
    "Tokens reported by Hermes and moderation",
    ["direction"],
)
LLM_TOKENS_BY_SOURCE = Counter(
    "mai_llm_tokens_by_source_total",
    "Tokens split by source and direction for AI cost attribution",
    ["source", "direction"],
)

# Создаём обе серии сразу, даже если обращений к модели ещё не было.
LLM_TOKENS.labels(direction="input").inc(0)
LLM_TOKENS.labels(direction="output").inc(0)
for _source in ("hermes", "moderation"):
    for _dir in ("input", "output"):
        LLM_TOKENS_BY_SOURCE.labels(source=_source, direction=_dir).inc(0)


def calculate_delta(current: int, previous: int) -> int:
    """Вычислить прирост накопительного счётчика."""
    if current >= previous:
        return current - previous
    else:
        return current


def record_tokens(input_delta: int, output_delta: int, source: str = "hermes") -> None:
    """Добавить расход одного завершённого обращения."""
    LLM_TOKENS.labels(direction="input").inc(input_delta)
    LLM_TOKENS.labels(direction="output").inc(output_delta)
    if source in ("hermes", "moderation"):
        LLM_TOKENS_BY_SOURCE.labels(source=source, direction="input").inc(input_delta)
        LLM_TOKENS_BY_SOURCE.labels(source=source, direction="output").inc(output_delta)


MODERATION = Counter(
    "mai_moderation_total", "Text moderation outcomes", ["channel", "result"]
)
ACTIONS = Counter(
    "mai_moderation_actions_total", "Session warnings and terminations", ["channel", "action"]
)
for _channel in _detectors:
    for _action in ("warn", "terminate"):
        ACTIONS.labels(channel=_channel, action=_action)
_pending = set()


async def _moderate(channel: str, text: str, on_match) -> None:
    try:
        result = await asyncio.wait_for(
            detector.classify(
                text,
                partial(ask_mai, record_tokens=partial(record_tokens, source="moderation")),
            ),
            timeout=12,
        )
        if result in {"model", "dictionary"} and on_match:
            await on_match()
    except Exception:
        result = "error"
    MODERATION.labels(channel=channel, result=result).inc()


def monitor_text(channel: str, text: str, on_match=None) -> bool:
    if not text:
        return False
    if detector.check(text):
        MODERATION.labels(channel=channel, result="dictionary").inc()
        return True
    if len(_pending) >= 8:
        MODERATION.labels(channel=channel, result="limited").inc()
        return False
    task = asyncio.create_task(_moderate(channel, text, on_match))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return False
