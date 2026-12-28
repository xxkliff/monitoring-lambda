"""Tests for moderation LLM quarantine, learned cap, and circuit breaker."""
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from app.detectors.profanity import ProfanityDetector


class TestProfanityHardening(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "custom_words.txt"

    async def test_quarantine_prevents_dictionary_poisoning(self):
        d = ProfanityDetector(set(), self.path, quarantine=True)
        ask = AsyncMock(return_value=[0])
        self.assertEqual(await d.classify("документы", ask), "model")
        # Live dictionary must remain unpoisoned in quarantine mode.
        self.assertFalse(d.check("документы"))
        self.assertFalse(self.path.exists())
        candidates = self.path.with_name("custom_words_candidates.txt")
        self.assertTrue(candidates.exists())
        self.assertIn("документы", candidates.read_text(encoding="utf-8"))

    async def test_learned_cap_is_bounded(self):
        d = ProfanityDetector(set(), self.path, quarantine=False, max_learned=2)
        await d.classify("альфа бета гамма", AsyncMock(return_value=[0, 1, 2]))
        self.assertEqual(len(d.learned), 2)

    async def test_circuit_breaker_opens_after_repeated_failures(self):
        d = ProfanityDetector(
            set(),
            self.path,
            quarantine=True,
            failure_threshold=2,
            circuit_open_seconds=60.0,
        )
        failing = AsyncMock(side_effect=TimeoutError("relay down"))
        with self.assertRaises(TimeoutError):
            await d.classify("словопервое", failing)
        with self.assertRaises(TimeoutError):
            await d.classify("слововторое", failing)
        # Third call must short-circuit without calling the external LLM.
        self.assertEqual(await d.classify("словотретье", failing), "limited")
        self.assertEqual(failing.await_count, 2)
