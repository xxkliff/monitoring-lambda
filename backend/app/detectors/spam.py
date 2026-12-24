"""Detect bursts of messages within one session."""

# TODO: Для каждой сессии храни очередь deque с ограничением длины и отметками времени сообщений.
# TODO: Убирай отметки за пределами последних 60 секунд и удаляй неактивные сессии.
# TODO: Подавай сигнал один раз при достижении 10 сообщений. Разрешай новое срабатывание, когда число сообщений в окне опустится ниже 10.
# TODO: Проверь границы окна и независимость сессий. Текст сообщений не сохраняй.

from collections import OrderedDict, deque
from time import monotonic


class SpamDetector:

    def __init__(self, limit: int = 10, window: float = 60, max_sessions: int = 10_000):
        if max_sessions < 1:
            raise ValueError("max_sessions must be positive")

        self.max_sessions = max_sessions
        self.limit = limit
        self.window = window
        self.sessions: OrderedDict[str, deque[float]] = OrderedDict()
        self.last_cleanup = monotonic()
        self.cleanup_interval = 60

    def check(self, session_id: str) -> bool:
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
            self.sessions[session_id] = deque(maxlen=self.limit)

        current = self.sessions[session_id]
        while current and current[0] <= now - self.window:
            current.popleft()

        if len(current) == self.limit - 1:
            is_spam = True
        else:
            is_spam = False

        current.append(now)
        return is_spam

    def clean_up(self) -> None:
        expired_sessions = []
        boundary = monotonic() - self.window
        for key, value in self.sessions.items():
            if value[-1] <= boundary:
                expired_sessions.append(key)

        for key in expired_sessions:
            del self.sessions[key]