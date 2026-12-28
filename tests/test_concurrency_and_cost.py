"""Tests for LLM concurrency limiter, AI token cost split, and session creation counter."""
import asyncio
from unittest import IsolatedAsyncioTestCase

from app import metrics
from app.concurrency import LLMConcurrencyLimiter, ServiceBusyError


class TestConcurrencyAndCost(IsolatedAsyncioTestCase):
    async def test_limiter_rejects_when_queue_full_and_releases(self):
        limiter = LLMConcurrencyLimiter(max_concurrency=1, max_queue=1, queue_timeout=0.5)
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def holder():
            async with limiter:
                entered.set()
                await gate.wait()

        t1 = asyncio.create_task(holder())
        await entered.wait()

        # Second request enters the single queue slot and waits.
        t2 = asyncio.create_task(self._acquire_briefly(limiter))
        await asyncio.sleep(0.05)

        # Third request exceeds max_queue=1 and fails immediately.
        with self.assertRaises(ServiceBusyError):
            async with limiter:
                pass

        gate.set()
        await asyncio.gather(t1, t2)

    async def test_limiter_times_out_in_queue(self):
        limiter = LLMConcurrencyLimiter(max_concurrency=1, max_queue=2, queue_timeout=0.1)
        async with limiter:
            with self.assertRaises(ServiceBusyError):
                async with limiter:
                    pass

    @staticmethod
    async def _acquire_briefly(limiter: LLMConcurrencyLimiter) -> None:
        async with limiter:
            return

    async def test_token_cost_split_by_source(self):
        h_in = metrics.LLM_TOKENS_BY_SOURCE.labels(source="hermes", direction="input")
        m_in = metrics.LLM_TOKENS_BY_SOURCE.labels(source="moderation", direction="input")
        total_in = metrics.LLM_TOKENS.labels(direction="input")

        b_h, b_m, b_t = h_in._value.get(), m_in._value.get(), total_in._value.get()
        metrics.record_tokens(120, 30, source="hermes")
        metrics.record_tokens(40, 10, source="moderation")

        self.assertEqual(h_in._value.get(), b_h + 120)
        self.assertEqual(m_in._value.get(), b_m + 40)
        self.assertEqual(total_in._value.get(), b_t + 160)
