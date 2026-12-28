"""Unit tests for monitoring/access/revoke.py."""
from pathlib import Path
import tempfile
import unittest

import revoke


class RevokeTests(unittest.TestCase):
    def test_revoke_and_clear_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "revoked_subjects.json"
            cutoff = revoke.revoke_subject(store, "user-sub-123", now=1_700_000_000)
            self.assertEqual(cutoff, 1_700_000_000)
            self.assertEqual(revoke.load_revocations(store), {"user-sub-123": 1_700_000_000})

            # Cutoff must never move backwards.
            self.assertEqual(revoke.revoke_subject(store, "user-sub-123", now=1_600_000_000), 1_700_000_000)
            self.assertTrue(revoke.clear_subject(store, "user-sub-123"))
            self.assertFalse(revoke.clear_subject(store, "user-sub-123"))
            self.assertEqual(revoke.load_revocations(store), {})

    def test_empty_subject_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "revoked_subjects.json"
            with self.assertRaises(ValueError):
                revoke.revoke_subject(store, "   ")
