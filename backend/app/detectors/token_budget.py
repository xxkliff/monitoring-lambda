from collections import deque
from time import monotonic

from app.performance import measure_detector


class TokenBudgetDetector:

    def __init__(
        self,
        request_limit: int = 100_000,
        window_limit: int = 300_000,
        session_limit: int = 1_000_000,
        window: float = 60,
    ) -> None:

        if min(request_limit, window_limit, session_limit, window) <= 0:
            raise ValueError("Лимиты должны быть положительными")

        self.request_limit = request_limit
        self.window_limit = window_limit
        self.session_limit = session_limit
        self.window = window

        self.reset()

    @measure_detector
    def check(self, input_tokens: int, output_tokens: int) -> set[str]:

        if input_tokens < 0 or output_tokens < 0:
            raise ValueError("Количество токенов не может быть отрицательным")

        now = monotonic()
        tokens = input_tokens + output_tokens
        incidents = set()

        self.clean_up(now)

        self.history.append((now, tokens))

        self.window_tokens += tokens
        self.total_tokens += tokens

        # Проверка расхода за один запрос
        if tokens > self.request_limit:
            incidents.add("request_limit")

        # Проверка расхода за временное окно
        if self.window_tokens >= self.window_limit and not self.window_triggered:
            self.window_triggered = True
            incidents.add("window_limit")

        # Проверка общего бюджета сессии
        if self.total_tokens >= self.session_limit and not self.session_triggered:
            self.session_triggered = True
            incidents.add("session_limit")

        return incidents

    def clean_up(self, now: float) -> None:

        boundary = now - self.window

        while self.history and self.history[0][0] <= boundary:
            timestamp, tokens = self.history.popleft()
            self.window_tokens -= tokens

        if self.window_tokens < self.window_limit:
            self.window_triggered = False

    def can_request(self) -> bool:

        self.clean_up(monotonic())

        return (
            self.window_tokens < self.window_limit
            and self.total_tokens < self.session_limit
        )

    def reset(self) -> None:

        self.history: deque[tuple[float, int]] = deque()

        self.window_tokens = 0
        self.total_tokens = 0

        self.window_triggered = False
        self.session_triggered = False