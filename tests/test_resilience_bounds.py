"""Resilience tests: bounded detector memory and non-blocking monitoring failure."""
import os
import unittest
from unittest.mock import patch


class TestMonitoringIndependenceAndBounds(unittest.TestCase):
    def test_spam_detector_memory_is_bounded(self):
        try:
            from app.detectors.spam import SpamDetector
        except ImportError:
            self.skipTest("backend dependencies not installed")

        detector = SpamDetector(limit=10, window=60, max_sessions=5, capacity=20)
        for idx in range(50):
            detector.record(f"session-{idx}")
        self.assertLessEqual(len(detector.sessions), 5)

    def test_active_session_tracker_memory_is_bounded(self):
        try:
            from app.active_sessions import ActiveSessionTracker
        except ImportError:
            self.skipTest("backend dependencies not installed")

        tracker = ActiveSessionTracker("web", ttl=300, max_sessions=5)
        for idx in range(50):
            tracker.touch(f"session-{idx}")
        self.assertLessEqual(tracker.count(), 5)

    def test_session_budgets_rejects_invalid_max_sessions(self):
        try:
            from app.session_budgets import SessionBudgets
        except ImportError:
            self.skipTest("backend dependencies not installed")

        with self.assertRaises(ValueError):
            SessionBudgets(max_sessions=0)
        budgets = SessionBudgets(max_sessions=3)
        self.assertEqual(budgets.max_sessions, 3)

    def test_llm_metrics_emit_never_blocks_when_socket_unavailable(self):
        try:
            from app import llm_metrics
        except ImportError:
            self.skipTest("backend dependencies not installed")

        with patch.dict(os.environ, {"MAI_LLM_SOCKET": "/nonexistent/mai-monitor.sock"}):
            # Must silently drop telemetry rather than fail the user request.
            llm_metrics.emit("ok", 0.25)
            llm_metrics.emit("timeout", 8.0)
