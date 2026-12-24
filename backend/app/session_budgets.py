"""Учёт вызовов Hermes. Вызывать внутри блокировки конкретного диалога."""

from collections import OrderedDict
from time import monotonic
from uuid import UUID

from app import metrics
from app.config import get_settings
from app.db import SessionLocal
from app.detectors.token_budget import TokenBudgetDetector
from app.models import AgentSession


class BudgetExceeded(Exception):
    def __init__(self, scope: str):
        self.scope = scope
        super().__init__(
            "Бюджет токенов этого диалога исчерпан."
            if scope == "session" else "Достигнут лимит токенов за временное окно. Повторите позже."
        )


class SessionBudgets:
    def __init__(self):
        # По времени последнего списания. Сохраняем только непустые окна.
        self.windows: OrderedDict[tuple[UUID, int], TokenBudgetDetector] = OrderedDict()

    def _expire(self):
        now = monotonic()
        while self.windows:
            oldest = next(iter(self.windows.values()))
            if oldest.history and oldest.history[-1][0] > now - oldest.window:
                break
            self.windows.popitem(last=False)

    def before_request(self, session_id: str) -> tuple[UUID, int, TokenBudgetDetector]:
        sid = UUID(session_id)
        self._expire()
        with SessionLocal() as db:
            row = db.get(AgentSession, sid)
            if row is None:
                raise LookupError("Диалог не найден")
            epoch = row.moderation_epoch
            total = row.total_tokens

        budget = self.windows.get((sid, epoch))
        if budget is None:
            settings = get_settings()
            budget = TokenBudgetDetector(
                request_limit=settings.token_request_limit,
                window_limit=settings.token_window_limit,
                session_limit=settings.token_session_limit,
                window=settings.token_window_seconds,
            )
        budget.total_tokens = total
        if not budget.can_request():
            scope = "session" if total >= budget.session_limit else "window"
            metrics.TOKEN_BLOCKED.labels(scope=scope).inc()
            raise BudgetExceeded(scope)
        return sid, epoch, budget

    def charge(self, sid: UUID, epoch: int, budget: TokenBudgetDetector,
               input_delta: int, output_delta: int) -> None:
        tokens = input_delta + output_delta
        metrics.TOKENS_PER_TURN.observe(tokens)
        if not tokens:
            return
        with SessionLocal.begin() as db:
            row = db.get(AgentSession, sid, with_for_update=True)
            if row is None or row.moderation_epoch != epoch:
                # Диалог удалён или сменился, пока модель готовила ответ.
                return
            budget.total_tokens = row.total_tokens
            incidents = budget.check(input_delta, output_delta)
            row.total_tokens = budget.total_tokens

        key = (sid, epoch)
        self.windows[key] = budget
        self.windows.move_to_end(key)
        for incident in incidents:
            metrics.TOKEN_EXCEEDED.labels(scope=incident.removesuffix("_limit")).inc()
