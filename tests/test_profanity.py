import asyncio
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app import metrics
from app.detectors.profanity import ProfanityDetector, detector


class TestProfanity(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "custom_words.txt"
        self.d = ProfanityDetector({" ТЕСТ ", "застрахуй"}, self.path)

    async def test_local(self):
        ask = AsyncMock()
        self.assertEqual(await self.d.classify("Тест!", ask), "dictionary")
        self.assertFalse(self.d.check("тестирование"))
        self.assertEqual(await self.d.classify("Застрахуй", ask), "no_match")
        self.assertTrue(detector.check("БЛЯДЬ!"))
        ask.assert_not_awaited()

    async def test_learn(self):
        ask = AsyncMock(return_value=[0])
        self.assertEqual(await self.d.classify("Пример, новое, новое!", ask), "model")
        ask.assert_awaited_once_with(["новое", "пример"])
        self.assertEqual(await self.d.classify("пример", ask), "no_match")
        self.assertEqual(await self.d.classify("НОВОЕ", ask), "dictionary")
        self.assertEqual(ask.await_count, 1)
        self.assertTrue(ProfanityDetector(set(), self.path).check("Новое"))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "новое\n")

    async def test_invalid(self):
        for result in ([1], [-1], ["левое"], [True], {}):
            with self.assertRaises(ValueError):
                await self.d.classify("пример", AsyncMock(return_value=result))
        self.assertFalse(self.path.exists())

    async def test_concurrent(self):
        ask = AsyncMock(return_value=[])
        await asyncio.gather(*(self.d.classify("пример", ask) for _ in range(5)))
        self.assertEqual(ask.await_count, 1)

    async def test_budget(self):
        ask = AsyncMock(return_value=[])
        for c in "абвгдежзик":
            await self.d.classify("пример" + c, ask)
        self.assertEqual(await self.d.classify("пример", ask), "limited")
        self.assertEqual(ask.await_count, 10)

    async def test_error(self):
        with patch.object(metrics, "detector", self.d), patch.object(
            metrics, "ask_mai", AsyncMock(side_effect=TimeoutError)
        ):
            counter = metrics.MODERATION.labels("web", "error")
            before = counter._value.get()
            metrics.monitor_text("web", "пример")
            await asyncio.gather(*metrics._pending)
            self.assertEqual(counter._value.get(), before + 1)
            self.assertFalse(self.path.exists())
