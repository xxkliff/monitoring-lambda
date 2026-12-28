"""Учёт вызовов Hermes. Вызывать внутри блокировки конкретного диалога."""

from collections import OrderedDict
from time import monotonic
from uuid import UUID

from app import metrics
from app.state_store import shared_state
from app.event_logging import report_incident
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
    def __init__(self, max_sessions: int = 10_000):
        if type(max_sessions) is not int or max_sessions < 1:
            raise ValueError("max_sessions must be a positive integer")
        self.max_sessions = max_sessions
        # По времени последнего списания. Сохраняем только непустые окна.
        self.windows: OrderedDict[tuple[UUID, int], TokenBudgetDetector] = OrderedDict()

    def _expire(self):
        now = monotonic()
        while self.windows:
            oldest = next(iter(self.windows.values()))
            if oldest.history and oldest.history[-1][0] > now - oldest.window:
                break
            self.windows.popitem(last=False)

    async def admit(self, session_id: str):
        sid, epoch, budget = self.before_request(session_id)
        used = await shared_state.record_token_window(f"{sid}:{epoch}", 0, window=budget.window)
        if used is not None and used >= budget.window_limit:
            metrics.TOKEN_BLOCKED.labels(scope="window").inc()
            report_incident("agent.request.blocked", "token_budget", "high",
                            budget_scope="window", total_tokens=used, limit=budget.window_limit)
            raise BudgetExceeded("window")
        return sid, epoch, budget

    async def settle(self, sid, epoch, budget, incoming, outgoing):
        tokens = incoming + outgoing
        incidents = self.charge(sid, epoch, budget, incoming, outgoing)
        if incidents is None:
            return
        used = await shared_state.record_token_window(f"{sid}:{epoch}", tokens, window=budget.window)
        if (used is not None and used - tokens < budget.window_limit <= used
                and "window_limit" not in incidents):
            metrics.TOKEN_EXCEEDED.labels(scope="window").inc()
            report_incident("agent.token_budget.exceeded", "token_budget", "medium",
                            budget_scope="window", limit=budget.window_limit, total_tokens=used,
                            input_tokens=incoming, output_tokens=outgoing)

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
            report_incident(
                "agent.request.blocked", "token_budget", "high", budget_scope=scope,
                total_tokens=total if scope == "session" else budget.window_tokens,
                limit=budget.session_limit if scope == "session" else budget.window_limit,
            )
            raise BudgetExceeded(scope)
        return sid, epoch, budget

    def charge(self, sid: UUID, epoch: int, budget: TokenBudgetDetector,
               input_delta: int, output_delta: int) -> set[str] | None:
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
        while len(self.windows) > self.max_sessions:
            self.windows.popitem(last=False)
        for incident in sorted(incidents):
            scope = incident.removesuffix("_limit")
            metrics.TOKEN_EXCEEDED.labels(scope=scope).inc()
            usage = {"request": tokens, "window": budget.window_tokens, "session": budget.total_tokens}
            report_incident(
                "agent.token_budget.exceeded", "token_budget", "medium",
                budget_scope=scope, limit=getattr(budget, incident), total_tokens=usage[scope],
                input_tokens=input_delta, output_tokens=output_delta,
            )
        return incidents
