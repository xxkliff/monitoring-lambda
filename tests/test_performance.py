import asyncio
from inspect import iscoroutinefunction
from unittest.mock import patch

import pytest
from prometheus_client import REGISTRY

from app.detectors.profanity import ProfanityDetector
from app.detectors.spam import SpamDetector
from app.detectors.token_budget import TokenBudgetDetector
from app.detectors.tool_loop import ToolLoopDetector
from app.performance import measure_detector


def sample(name, suffix="count"):
    return REGISTRY.get_sample_value(
        "mai_detector_duration_seconds_" + suffix, {"detector": name}
    )


class SyncProbe:
    @measure_detector
    def check(self, value, *, fail=False):
        if fail:
            raise ValueError("sync error")
        return value


class AsyncProbe:
    @measure_detector
    async def check(self, value, *, fail=False):
        await asyncio.sleep(0)
        if fail:
            raise ValueError("async error")
        return value


@pytest.mark.parametrize("cls", [SyncProbe, AsyncProbe])
@pytest.mark.parametrize("fail", [True, False])
def test_duration_and_contract(cls, fail):
    probe = cls()
    name = cls.__name__
    assert probe.check.__name__ == "check"
    assert iscoroutinefunction(probe.check) == (cls is AsyncProbe)
    count, total = sample(name), sample(name, "sum")
    token = object()

    def invoke():
        value = probe.check(token, fail=fail)
        if cls is AsyncProbe:
            assert sample(name) == count
            return asyncio.run(value)
        return value

    with patch("app.performance.perf_counter", side_effect=[5, 5.125]):
        if fail:
            with pytest.raises(ValueError, match="error"):
                invoke()
        else:
            assert invoke() is token
    assert sample(name) == count + 1
    assert sample(name, "sum") == total + 0.125


def test_detector_entry_points():
    spam = SpamDetector()
    profanity = ProfanityDetector(set())
    calls = {
        "SpamDetector": lambda: spam.check("synthetic"),
        "TokenBudgetDetector": lambda: TokenBudgetDetector().check(1, 2),
        "ToolLoopDetector": lambda: ToolLoopDetector().check("example", {}),
        "ProfanityDetector": lambda: profanity.check("demo"),
        "ProfanityDetector.classify": lambda: asyncio.run(profanity.classify("demo", None)),
    }
    for name, call in calls.items():
        before = sample(name)
        call()
        assert sample(name) == before + 1
