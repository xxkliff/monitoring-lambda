import unittest
from unittest.mock import Mock, patch

import httpx

if __package__:
    from . import console
else:
    import console


class LogoutTests(unittest.TestCase):
    def test_browser_follows_keycloak(self):
        history = Mock()
        with patch.object(console, "open_browser", history.browser):
            console.end_session(history.client, True, [])
        self.assertEqual([c[0] for c in history.mock_calls], ["client.logout", "client.close", "browser"])
        history.browser.assert_called_once_with("http://localhost:3000/logout")

    def test_cancel_before_sign_in(self):
        with patch.object(console, "open_browser") as browser:
            console.end_session(Mock(), False, [])
            browser.assert_not_called()

    def test_failed_logout_still_offers_manual_link(self):
        client = Mock()
        client.logout.side_effect = httpx.ConnectError("offline")
        with patch.object(console, "open_browser", return_value=False):
            notices = []
            console.end_session(client, True, notices)
            self.assertIn(console.GRAFANA_LOGOUT, notices[-1])
        client.close.assert_called_once()
