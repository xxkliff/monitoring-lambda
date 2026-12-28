"""Optional asynchronous shared windows. Redis owns the clock and atomic updates."""
import asyncio
import os
from time import monotonic
from uuid import uuid4

import redis.asyncio as redis
from redis.exceptions import RedisError
from prometheus_client import Counter

STATE_FALLBACKS = Counter(
    "mai_state_store_fallback_total",
    "Times shared Redis state fell back to local in-memory state",
    ["operation"],
)
for _op in ("spam", "active_sessions", "token_window"):
    STATE_FALLBACKS.labels(operation=_op)

# The optional timestamp is only supplied by deterministic tests.
_WINDOW = """
local key = KEYS[1]
local window = tonumber(ARGV[1])
local clock = redis.call('TIME')
local now = tonumber(ARGV[2]) or (clock[1] + clock[2] / 1000000)
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
"""
_SPAM = _WINDOW + """
local limit, capacity = tonumber(ARGV[3]), tonumber(ARGV[4])
local count = redis.call('ZCARD', key)
if capacity > 0 and count >= capacity then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    return {0, math.max(1, math.ceil(window - (now - tonumber(oldest[2]))))}
end
redis.call('ZADD', key, now, ARGV[5])
if capacity == 0 and count >= limit then
    redis.call('ZREMRANGEBYRANK', key, 0, count - limit)
end
redis.call('EXPIRE', key, math.ceil(window) + 5)
return {count == limit - 1 and 1 or 0, 0}
"""
_ACTIVE = _WINDOW + """
if ARGV[3] == 'touch' then
    redis.call('ZADD', key, now, ARGV[4])
    redis.call('ZREMRANGEBYRANK', key, 0, -tonumber(ARGV[5]) - 1)
    redis.call('EXPIRE', key, math.ceil(window) + 30)
elseif ARGV[3] == 'remove' then
    redis.call('ZREM', key, ARGV[4])
end
return redis.call('ZCARD', key)
"""
_TOKENS = _WINDOW + """
local tokens = tonumber(ARGV[3])
if tokens > 0 then
    redis.call('ZADD', key, now, ARGV[3] .. ':' .. ARGV[4])
    redis.call('EXPIRE', key, math.ceil(window) + 10)
end
local total = 0
for _, item in ipairs(redis.call('ZRANGE', key, 0, -1)) do
    total = total + tonumber(string.match(item, '^%d+'))
end
return total
"""


class SharedStateStore:
    def __init__(self, client=None, url: str | None = None) -> None:
        self._client = client
        self._url = url if url is not None else os.getenv("REDIS_URL", "").strip()
        self._retry_at = 0.0

    @property
    def enabled(self):
        return self._client is not None or bool(self._url)

    def _get_client(self):
        if self._client is None and self._url:
            self._client = redis.Redis.from_url(
                self._url, socket_connect_timeout=0.5, socket_timeout=0.5,
                max_connections=50, decode_responses=True,
            )
        return self._client

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._retry_at = 0.0

    async def _run(self, operation, script, key, window, now, *args):
        if not self.enabled:
            return None
        if monotonic() >= self._retry_at:
            try:
                client = self._get_client()
                return await asyncio.wait_for(
                    client.eval(script, 1, key, window, "" if now is None else now, *args),
                    timeout=0.6,
                )
            except (RedisError, OSError, ValueError):
                self._retry_at = monotonic() + 2
        STATE_FALLBACKS.labels(operation=operation).inc()
        return None

    async def record_sliding_window(
        self, namespace: str, session_id: str, *, window: float, limit: int,
        capacity: int | None, now: float | None = None,
    ) -> tuple[bool, int] | None:
        result = await self._run("spam", _SPAM, f"mai:{namespace}:{session_id}",
                                 window, now, limit, capacity or 0, uuid4().hex)
        if result is None:
            return None
        return bool(result[0]), int(result[1])

    async def touch_active_session(
        self, channel: str, session_id: str, *, ttl: float = 300.0,
        now: float | None = None, action: str = "touch", max_sessions: int = 10_000,
    ) -> int | None:
        return await self._run("active_sessions", _ACTIVE, f"mai:active_sessions:{channel}",
                               ttl, now, action, session_id, max_sessions)

    async def record_token_window(
        self, session_key: str, tokens: int, *, window: float = 60.0, now: float | None = None,
    ) -> int | None:
        return await self._run("token_window", _TOKENS, f"mai:token_window:{session_key}",
                               window, now, tokens, uuid4().hex)


shared_state = SharedStateStore()
