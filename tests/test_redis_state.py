"""Tests for optional Redis shared state across multiple backend replicas and graceful fallback."""
import unittest

from app.detectors.spam import SpamDetector
from app.state_store import SharedStateStore


class _InMemoryPipeline:
    def __init__(self, store: dict[str, dict[str, float]]) -> None:
        self._store = store
        self._ops: list = []

    def zremrangebyscore(self, key: str, min_score, max_score: float):
        def _op():
            zset = self._store.setdefault(key, {})
            removed = [m for m, s in zset.items() if s <= max_score]
            for m in removed:
                del zset[m]
            return len(removed)
        self._ops.append(_op)
        return self

    def zcard(self, key: str):
        self._ops.append(lambda: len(self._store.get(key, {})))
        return self

    def zrange(self, key: str, start: int, end: int, *, withscores: bool = False):
        def _op():
            items = sorted(self._store.get(key, {}).items(), key=lambda kv: (kv[1], kv[0]))
            stop = None if end == -1 else end + 1
            sliced = items[start:stop]
            return sliced if withscores else [m for m, _ in sliced]
        self._ops.append(_op)
        return self

    def zadd(self, key: str, mapping: dict[str, float]):
        def _op():
            zset = self._store.setdefault(key, {})
            zset.update(mapping)
            return len(mapping)
        self._ops.append(_op)
        return self

    def expire(self, key: str, seconds: int):
        self._ops.append(lambda: True)
        return self

    def execute(self):
        return [op() for op in self._ops]


class _InMemoryRedis:
    def __init__(self) -> None:
        self._store: dict[str, dict[str, float]] = {}

    def pipeline(self) -> _InMemoryPipeline:
        return _InMemoryPipeline(self._store)


class _BrokenRedis:
    def pipeline(self):
        raise ConnectionError("redis unreachable")


class TestRedisSharedState(unittest.TestCase):
    def test_shared_spam_and_rate_limit_across_two_replicas(self):
        shared_redis = _InMemoryRedis()
        store_a = SharedStateStore(client=shared_redis)
        store_b = SharedStateStore(client=shared_redis)

        replica_a = SpamDetector(limit=3, window=60, capacity=5, store=store_a)
        replica_b = SpamDetector(limit=3, window=60, capacity=5, store=store_b)

        # Interleave messages across two replicas for the same session.
        self.assertEqual(replica_a.record("s1"), (False, 0))
        self.assertEqual(replica_b.record("s1"), (False, 0))
        # 3rd message crosses spam threshold across replicas.
        self.assertEqual(replica_a.record("s1"), (True, 0))
        self.assertEqual(replica_b.record("s1"), (False, 0))
        self.assertEqual(replica_a.record("s1"), (False, 0))
        # 6th message exceeds capacity=5 and is rate-limited.
        crossed, retry_after = replica_b.record("s1")
        self.assertFalse(crossed)
        self.assertGreaterEqual(retry_after, 1)

    def test_active_sessions_and_token_window_in_redis(self):
        store = SharedStateStore(client=_InMemoryRedis())
        self.assertEqual(store.touch_active_session("web", "s1", ttl=60, now=100.0), 1)
        self.assertEqual(store.touch_active_session("web", "s2", ttl=60, now=110.0), 2)
        self.assertEqual(store.touch_active_session("web", "s3", ttl=60, now=165.0), 2)

        self.assertEqual(store.record_token_window("s1:0", 1000, window=60, now=100.0), 1000)
        self.assertEqual(store.record_token_window("s1:0", 2500, window=60, now=120.0), 3500)
        self.assertEqual(store.record_token_window("s1:0", 500, window=60, now=165.0), 3000)

    def test_graceful_fallback_to_memory_when_redis_fails(self):
        broken_store = SharedStateStore(client=_BrokenRedis())
        detector = SpamDetector(limit=2, window=60, capacity=3, store=broken_store)
        # Must seamlessly fall back to local memory without raising.
        self.assertEqual(detector.record("s-fallback"), (False, 0))
        self.assertEqual(detector.record("s-fallback"), (True, 0))
        self.assertEqual(detector.record("s-fallback"), (False, 0))
        crossed, retry_after = detector.record("s-fallback")
        self.assertFalse(crossed)
        self.assertGreaterEqual(retry_after, 1)
