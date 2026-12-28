"""Detect bursts of messages within one session."""


from collections import OrderedDict, deque
from time import monotonic
from math import ceil, isfinite

from app.performance import measure_detector
from app.state_store import SharedStateStore, shared_state


class SpamDetector:

    def __init__(
        self,
        limit: int = 10,
        window: float = 60,
        max_sessions: int = 10_000,
        *,
        capacity: int | None = None,
        store: SharedStateStore | None = None,
        namespace: str = "spam",
    ):
        if type(limit) is not int or limit < 1 or not isfinite(window) or window <= 0:
            raise ValueError("limit and window must be positive")
        if type(max_sessions) is not int or max_sessions < 1:
            raise ValueError("max_sessions must be positive")

        if capacity is not None and (type(capacity) is not int or capacity < limit):
            raise ValueError("capacity must be at least the spam threshold")
        self.capacity = capacity
        self.max_sessions = max_sessions
        self.limit = limit
        self.window = window
        self.store = store
        self.namespace = namespace
        self.sessions: OrderedDict[str, deque[float]] = OrderedDict()
        self.last_cleanup = monotonic()
        self.cleanup_interval = 60

    def check(self, session_id: str) -> bool:
        crossed, _ = self.record(session_id)
        return crossed

    @measure_detector
    async def record_shared(self, session_id: str) -> tuple[bool, int]:
        store = self.store if self.store is not None else shared_state
        result = await store.record_sliding_window(
            self.namespace, session_id, window=self.window, limit=self.limit, capacity=self.capacity,
        )
        # Mirror accepted messages for short outages. Never prolong a rejected window.
        if result is None:
            return self._local(session_id)
        if not result[1]:
            self._local(session_id)
        return result

    @measure_detector
    def record(self, session_id: str) -> tuple[bool, int]:
        """Synchronous local-only entry point."""
        return self._local(session_id)

    def _local(self, session_id: str) -> tuple[bool, int]:
        capacity = self.capacity
        now = monotonic()
        if now - self.last_cleanup >= self.cleanup_interval:
            self.clean_up()
            self.last_cleanup = now

        if session_id in self.sessions:
            self.sessions.move_to_end(session_id)
        else:
            if len(self.sessions) >= self.max_sessions:
                # The least recently active session is always first.
                self.sessions.popitem(last=False)
            self.sessions[session_id] = deque(maxlen=capacity or self.limit)

        current = self.sessions[session_id]
        while current and current[0] <= now - self.window:
            current.popleft()

        if capacity is not None and len(current) >= capacity:
            return False, max(1, ceil(self.window - (now - current[0])))
        crossed = len(current) == self.limit - 1
        current.append(now)
        return crossed, 0

    def clean_up(self) -> None:
        expired_sessions = []
        boundary = monotonic() - self.window
        for key, value in self.sessions.items():
            if value[-1] <= boundary:
                expired_sessions.append(key)

        for key in expired_sessions:
            del self.sessions[key]