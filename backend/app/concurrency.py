"""Bounded concurrency and queue limiter for LLM turns."""
import asyncio
import os

from prometheus_client import Counter, Gauge


LLM_ACTIVE_TURNS = Gauge("mai_llm_active_turns", "Active concurrent LLM prompt turns")
LLM_QUEUE_DEPTH = Gauge("mai_llm_queue_depth", "Requests waiting in the LLM execution queue")
LLM_QUEUE_REJECTED = Counter(
    "mai_llm_queue_rejected_total",
    "LLM requests rejected due to concurrency queue saturation",
    ["reason"],
)
for _reason in ("full", "timeout"):
    LLM_QUEUE_REJECTED.labels(reason=_reason)


class ServiceBusyError(RuntimeError):
    """Raised when the bounded LLM execution queue is full or timed out."""


class LLMConcurrencyLimiter:
    def __init__(
        self,
        max_concurrency: int | None = None,
        max_queue: int | None = None,
        queue_timeout: float | None = None,
    ) -> None:
        self.max_concurrency = max(
            1, max_concurrency if max_concurrency is not None else int(os.getenv("LLM_MAX_CONCURRENCY", "16"))
        )
        self.max_queue = max(
            0, max_queue if max_queue is not None else int(os.getenv("LLM_MAX_QUEUE", "64"))
        )
        self.queue_timeout = max(
            0.1,
            queue_timeout
            if queue_timeout is not None
            else float(os.getenv("LLM_QUEUE_TIMEOUT_SECONDS", "15")),
        )
        self._sem: asyncio.Semaphore | None = None
        self._waiting = 0

    def _semaphore(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.max_concurrency)
        return self._sem

    async def __aenter__(self) -> "LLMConcurrencyLimiter":
        sem = self._semaphore()
        if sem.locked():
            if self._waiting >= self.max_queue:
                LLM_QUEUE_REJECTED.labels(reason="full").inc()
                raise ServiceBusyError("Сервис временно перегружен. Повторите запрос через несколько секунд.")
            self._waiting += 1
            LLM_QUEUE_DEPTH.set(self._waiting)
            try:
                await asyncio.wait_for(sem.acquire(), timeout=self.queue_timeout)
            except TimeoutError as exc:
                LLM_QUEUE_REJECTED.labels(reason="timeout").inc()
                raise ServiceBusyError("Превышено время ожидания в очереди. Повторите запрос позже.") from exc
            finally:
                self._waiting -= 1
                LLM_QUEUE_DEPTH.set(self._waiting)
        else:
            await sem.acquire()
        LLM_ACTIVE_TURNS.inc()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        LLM_ACTIVE_TURNS.dec()
        self._semaphore().release()


llm_limiter = LLMConcurrencyLimiter()
