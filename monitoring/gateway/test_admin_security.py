"""Tests for Keycloak realm hardening and Access API revocation/RBAC policies."""
import json
from pathlib import Path
import unittest


REALM_PATH = Path(__file__).resolve().parents[1] / "access" / "keycloak" / "mai-monitoring-realm.json"


class KeycloakRealmPolicyTests(unittest.TestCase):
    def setUp(self):
        self.realm = json.loads(REALM_PATH.read_text(encoding="utf-8"))

    def test_brute_force_and_password_policy_enabled(self):
        self.assertTrue(self.realm["bruteForceProtected"])
        self.assertLessEqual(self.realm["failureFactor"], 5)
        self.assertIn("length(12)", self.realm["passwordPolicy"])
        self.assertLessEqual(self.realm["accessTokenLifespan"], 300)

    def test_admin_and_login_events_enabled(self):
        self.assertTrue(self.realm["eventsEnabled"])
        self.assertTrue(self.realm["adminEventsEnabled"])
        self.assertIn("jboss-logging", self.realm["eventsListeners"])
        self.assertIn("LOGIN_ERROR", self.realm["enabledEventTypes"])

    def test_separation_of_duties_roles_present(self):
        roles = {item["name"] for item in self.realm["roles"]["realm"]}
        for required in ("viewer", "analyst", "ops_admin", "superadmin"):
            self.assertIn(required, roles)
