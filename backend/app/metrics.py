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
_detectors = {channel: SpamDetector(capacity=20) for channel in ("web", "telegram")}
for _channel in _detectors:
    SPAM_EVENTS.labels(channel=_channel)
    RATE_LIMITED.labels(channel=_channel)


def record_message(channel: str, session_id: str) -> tuple[bool, int]:
    crossed, retry_after = _detectors[channel].record(session_id)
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

# Создаём обе серии сразу, даже если обращений к модели ещё не было.
LLM_TOKENS.labels(direction="input").inc(0)
LLM_TOKENS.labels(direction="output").inc(0)


def calculate_delta(current: int, previous: int) -> int:
    """Вычислить прирост накопительного счётчика."""

    # TODO:
    # Если current >= previous, вернуть current - previous.
    # Иначе считаем, что Hermes сбросил счётчик:
    # вернуть current.
    if current >= previous:
        return current - previous
    else:
        return current


def record_tokens(input_delta: int, output_delta: int) -> None:
    """Добавить расход одного завершённого обращения."""

    # TODO: увеличить счётчик входных токенов.
    # Образец:
    LLM_TOKENS.labels(direction="input").inc(input_delta)
    # TODO: аналогично увеличить счётчик выходных токенов.
    LLM_TOKENS.labels(direction="output").inc(output_delta)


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
            detector.classify(text, partial(ask_mai, record_tokens=record_tokens)), timeout=12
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
