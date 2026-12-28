"""Учёт активных сессий по времени последнего сообщения."""

import asyncio
from collections import OrderedDict
from math import isfinite
from time import monotonic

from prometheus_client import Gauge

from app.state_store import shared_state


ACTIVE_SESSIONS = Gauge(name="mai_active_sessions", documentation="Number of active chat sessions",
                        labelnames=["channel"])


class ActiveSessionTracker:
    """Один экземпляр отслеживает один канал в пределах процесса."""

    def __init__(
        self,
        channel: str,
        ttl: float = 300.0,
        max_sessions: int = 10_000,
    ) -> None:
        if channel not in ("web", "telegram"):
            raise ValueError("Unsupported channel")
        if type(ttl) not in (int, float) or not isfinite(ttl) or ttl <= 0:
            raise ValueError("TTL must be a positive finite number")
        if type(max_sessions) is not int or max_sessions <= 0:
            raise ValueError("max_sessions must be a positive integer")
        self.channel = channel
        self.ttl = ttl
        self.max_sessions = max_sessions
        self.sessions: OrderedDict[str, float] = OrderedDict()
        self.gauge = ACTIVE_SESSIONS.labels(channel=self.channel)
        self.gauge.set(0)

    async def update(self, action: str, session_id: str = "") -> None:
        if action == "touch":
            self.touch(session_id)
        elif action == "remove":
            self.remove(session_id)
        elif action == "cleanup":
            self.cleanup()
        else:
            raise ValueError("Unknown session operation")
        count = await shared_state.touch_active_session(
            self.channel, session_id, ttl=self.ttl, action=action, max_sessions=self.max_sessions,
        )
        if count is not None:
            self.gauge.set(count)

    def touch(self, session_id: str) -> None:
        """Обновить активность и вытеснить старейшую запись при переполнении."""
        now = monotonic()
        self._expire(now)
        self.sessions[session_id] = now
        self.sessions.move_to_end(session_id)
        if len(self.sessions) > self.max_sessions:
            self.sessions.popitem(last=False)
        self.gauge.set(len(self.sessions))

    def _expire(self, now: float) -> None:
        cutoff = now - self.ttl
        while self.sessions and next(iter(self.sessions.values())) <= cutoff:
            self.sessions.popitem(last=False)

    def cleanup(self) -> None:
        self._expire(monotonic())
        self.gauge.set(len(self.sessions))

    def remove(self, session_id: str) -> None:
        """Удалить запись из статистики, сохранив историю чата."""
        self.sessions.pop(session_id, None)
        self.cleanup()

    def count(self) -> int:
        self.cleanup()
        return len(self.sessions)


trackers = {channel: ActiveSessionTracker(channel) for channel in ("web", "telegram")}


async def cleanup_loop(
    trackers: list[ActiveSessionTracker],
    interval: float = 30.0,
) -> None:
    """Обновлять онлайн даже при отсутствии новых сообщений."""
    if not isfinite(interval) or interval <= 0:
        raise ValueError("Cleanup interval must be positive and finite")
    while True:
        await asyncio.sleep(interval)
        for tracker in trackers:
            await tracker.update("cleanup")
