"""Optional Redis-backed shared state for multi-replica detector coordination.

When REDIS_URL is unset or Redis is unreachable, callers transparently fall back
to bounded in-memory state so chat availability is never coupled to Redis.
"""
from math import ceil
import os
import time
from uuid import uuid4

from prometheus_client import Counter

STATE_FALLBACKS = Counter(
    "mai_state_store_fallback_total",
    "Times shared Redis state fell back to local in-memory state",
    ["operation"],
)
for _op in ("spam", "active_sessions", "token_window"):
    STATE_FALLBACKS.labels(operation=_op)


class SharedStateStore:
    def __init__(self, client=None, url: str | None = None) -> None:
        self._client = client
        self._url = url if url is not None else os.getenv("REDIS_URL", "").strip()

    def _get_client(self):
        if self._client is not None:
            return self._client
        if not self._url:
            return None
        import redis

        self._client = redis.Redis.from_url(
            self._url,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            decode_responses=True,
        )
        return self._client

    def record_sliding_window(
        self,
        namespace: str,
        session_id: str,
        *,
        window: float,
        limit: int,
        capacity: int | None,
        now: float | None = None,
    ) -> tuple[bool, int] | None:
        client = self._get_client()
        if client is None:
            return None
        ts = time.time() if now is None else now
        redis_key = f"mai:{namespace}:{session_id}"
        cutoff = ts - window
        try:
            pipe = client.pipeline()
            pipe.zremrangebyscore(redis_key, "-inf", cutoff)
            pipe.zcard(redis_key)
            pipe.zrange(redis_key, 0, 0, withscores=True)
            _, count, oldest = pipe.execute()

            if capacity is not None and count >= capacity:
                oldest_ts = oldest[0][1] if oldest else ts
                return False, max(1, ceil(window - (ts - oldest_ts)))

            crossed = count == limit - 1
            member = f"{ts:.6f}:{uuid4().hex[:8]}"
            pipe = client.pipeline()
            pipe.zadd(redis_key, {member: ts})
            pipe.expire(redis_key, max(1, int(ceil(window)) + 5))
            pipe.execute()
            return crossed, 0
        except Exception:
            STATE_FALLBACKS.labels(operation="spam").inc()
            return None

    def touch_active_session(
        self, channel: str, session_id: str, *, ttl: float = 300.0, now: float | None = None
    ) -> int | None:
        client = self._get_client()
        if client is None:
            return None
        ts = time.time() if now is None else now
        redis_key = f"mai:active_sessions:{channel}"
        try:
            pipe = client.pipeline()
            pipe.zremrangebyscore(redis_key, "-inf", ts - ttl)
            pipe.zadd(redis_key, {session_id: ts})
            pipe.zcard(redis_key)
            pipe.expire(redis_key, max(1, int(ceil(ttl)) + 30))
            _, _, count, _ = pipe.execute()
            return int(count)
        except Exception:
            STATE_FALLBACKS.labels(operation="active_sessions").inc()
            return None

    def record_token_window(
        self, session_key: str, tokens: int, *, window: float = 60.0, now: float | None = None
    ) -> int | None:
        client = self._get_client()
        if client is None:
            return None
        ts = time.time() if now is None else now
        redis_key = f"mai:token_window:{session_key}"
        try:
            pipe = client.pipeline()
            pipe.zremrangebyscore(redis_key, "-inf", ts - window)
            if tokens > 0:
                pipe.zadd(redis_key, {f"{tokens}:{uuid4().hex[:8]}": ts})
            pipe.zrange(redis_key, 0, -1)
            pipe.expire(redis_key, max(1, int(ceil(window)) + 10))
            results = pipe.execute()
            entries = results[2] if tokens > 0 else results[1]
            return sum(int(str(item).split(":", 1)[0]) for item in entries)
        except Exception:
            STATE_FALLBACKS.labels(operation="token_window").inc()
            return None


shared_state = SharedStateStore()
