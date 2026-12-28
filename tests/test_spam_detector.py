"""Behavioral tests for the in-memory spam detector, without real delays."""

from types import SimpleNamespace

import pytest

from app.detectors import spam


@pytest.fixture
def clock(monkeypatch):
    timer = SimpleNamespace(now=0.0)
    monkeypatch.setattr(spam, "monotonic", lambda: timer.now)
    return timer


def test_default_burst_triggers_once_and_bounds_history(clock):
    detector = spam.SpamDetector()
    alerts = [i for i in range(1, 101) if detector.check("A")]
    assert alerts == [10]
    assert len(detector.sessions["A"]) == 10


def test_sessions_are_independent(clock):
    detector = spam.SpamDetector(limit=3)
    assert [detector.check(key) for key in "ABABAB"] == [
        False, False, False, False, True, True,
    ]


@pytest.mark.parametrize("elapsed, expected", [(9.999, True), (10.0, False), (10.001, False)])
def test_left_edge_is_exclusive(clock, elapsed, expected):
    detector = spam.SpamDetector(limit=2, window=10)
    assert detector.check("A") is False
    clock.now = elapsed
    assert detector.check("A") is expected


def test_rearm_after_partial_expiry(clock):
    detector = spam.SpamDetector(limit=3, window=10)
    for clock.now, expected in [(0, False), (1, False), (2, True), (3, False), (11, True)]:
        assert detector.check("A") is expected
    clock.now = 30
    assert detector.check("A") is False
    assert detector.check("A") is False
    assert detector.check("A") is True


def test_single_message_threshold(clock):
    detector = spam.SpamDetector(limit=1, window=5)
    assert detector.check("A") is True
    assert detector.check("A") is False
    clock.now = 5
    assert detector.check("A") is True


def test_cleanup_removes_only_fully_expired_sessions(clock):
    detector = spam.SpamDetector(limit=3, window=10)
    detector.clean_up()
    for key in ("expired", "active", "also-expired"):
        detector.check(key)
    clock.now = 5
    detector.check("active")
    clock.now = 10
    detector.clean_up()
    detector.clean_up()
    assert set(detector.sessions) == {"active"}
    assert detector.check("active") is False
    assert detector.check("active") is True


def test_lazy_cleanup_respects_custom_interval_and_restarts_timer(clock):
    detector = spam.SpamDetector(window=3)
    detector.cleanup_interval = 7
    detector.check("A")
    clock.now = 6
    detector.check("B")
    assert set(detector.sessions) == {"A", "B"}
    clock.now = 7
    detector.check("C")
    assert set(detector.sessions) == {"B", "C"}
    clock.now = 13
    detector.check("D")
    assert set(detector.sessions) == {"B", "C", "D"}
    clock.now = 14
    detector.check("E")
    assert set(detector.sessions) == {"D", "E"}


def test_lru_refresh_preserves_history_and_evicts_least_recent(clock):
    detector = spam.SpamDetector(limit=3, max_sessions=3)
    for key in "ABCAD":
        assert detector.check(key) is False
    assert set(detector.sessions) == {"A", "C", "D"}
    assert detector.check("A") is True
    assert detector.check("B") is False
    assert set(detector.sessions) == {"A", "B", "D"}
    assert detector.check("B") is False
    assert detector.check("B") is True


def test_capacity_one_under_session_churn(clock):
    detector = spam.SpamDetector(max_sessions=1)
    for i in range(1000):
        assert detector.check(str(i)) is False
        assert list(detector.sessions) == [str(i)]


@pytest.mark.parametrize("capacity", [0, -1])
def test_invalid_capacity_is_rejected(capacity):
    with pytest.raises(ValueError, match="max_sessions"):
        spam.SpamDetector(max_sessions=capacity)


def test_capacity_does_not_extend_window(clock):
    detector = spam.SpamDetector(limit=2, capacity=3, window=10)
    assert detector.record("A") == (False, 0)
    clock.now = 1
    assert detector.record("A") == (True, 0)
    assert detector.record("A") == (False, 0)
    clock.now = 9.8
    assert detector.record("A") == (False, 1)
    assert detector.record("B") == (False, 0)
    clock.now = 10
    assert detector.record("A") == (False, 0)


@pytest.mark.parametrize("options", [{"limit": 0}, {"window": 0}, {"window": float("nan")}, {"capacity": 9}])
def test_invalid_spam_options(options):
    with pytest.raises(ValueError):
        spam.SpamDetector(**options)
