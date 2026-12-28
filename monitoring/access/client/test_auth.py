import unittest
from unittest.mock import patch

import httpx

if __package__:
    from . import auth
else:
    import auth


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.client = auth.KeycloakClient("http://localhost:8080/", "monitoring-cli", "mai-monitoring")
        self.addCleanup(self.client.close)
        self.http = self.client.http_client

    def test_no_login(self):
        with self.assertRaises(PermissionError):
            self.client.get_user_info()
        self.client.logout()
        self.client.close()
        self.assertTrue(self.http.is_closed)

    @patch.object(auth, "monotonic", return_value=100)
    @patch.object(auth, "sleep")
    def test_login_refresh_profile_logout(self, sleep, clock):
        url = "http://localhost:8080/realms/mai-monitoring/protocol/openid-connect/"
        def reply(data, status=200):
            return httpx.Response(status, json=data, request=httpx.Request("POST", url))

        responses = [
            reply({"device_code": "code", "expires_in": 60}),
            reply({"error": "authorization_pending"}, 400),
            reply({"error": "slow_down"}, 400),
            reply({"access_token": "first", "refresh_token": "old", "expires_in": 30}),
            reply({"access_token": "second", "refresh_token": "new", "expires_in": 30}),
            reply({}),
        ]
        with patch.object(self.http, "post", side_effect=responses) as post:
            self.assertTrue(self.client.wait_for_authorization(self.client.request_device_code()))
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [5, 5, 10])
            self.assertTrue(self.client.is_authenticated())
            clock.return_value = 130
            self.assertFalse(self.client.is_authenticated())
            with patch.object(self.http, "get", return_value=reply({"sub": "test"})) as get:
                self.assertEqual(self.client.get_user_info(), {"sub": "test"})
                get.assert_called_once_with(url + "userinfo", headers={"Authorization": "Bearer second"})
            self.client.logout()
            post.assert_called_with(url + "logout", data={"client_id": "monitoring-cli", "refresh_token": "new"})
            self.assertFalse(self.client.is_authenticated())

    def test_logout_timeout(self):
        self.client.access_token = "old"
        self.client.refresh_token = "refresh"
        self.client.expires_at = 123
        with patch.object(self.http, "post", side_effect=httpx.ReadTimeout("timeout")):
            with self.assertRaises(httpx.ReadTimeout):
                self.client.logout()
        self.assertIsNone(self.client.access_token)
        self.assertIsNone(self.client.refresh_token)
        self.assertEqual(self.client.expires_at, 0)

    def test_rejected_token(self):
        self.client.access_token = "invalid"
        self.client.expires_at = auth.monotonic() + 60
        rejected = httpx.Response(401, request=httpx.Request("GET", "https://example.org"))
        with patch.object(self.http, "get", return_value=rejected):
            with self.assertRaises(httpx.HTTPStatusError):
                self.client.get_user_info()
        self.assertFalse(self.client.is_authenticated())


if __name__ == "__main__":
    unittest.main()
