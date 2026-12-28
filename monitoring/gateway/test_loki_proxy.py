import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

import holmes_proxy as proxy


class LokiTests(unittest.TestCase):
    url = "/loki/api/v1/query_range"
    params = dict(query=proxy.SELECTOR, start="2026-01-01T00:00:00Z",
                  end="2026-01-01T01:00:00Z", limit=500)
    client = TestClient(proxy.app)
    token = "t" * 32
    headers = {"Authorization": "Bearer " + token}
    event = dict(service="mai-agent-backend", channel="web", conversation_id="a"*32,
                 event="security.session.warned", score=3, text="private", request_id="private")

    def setUp(self):
        read = patch.object(proxy.Path, "read_text", return_value=self.token)
        read.start()
        self.addCleanup(read.stop)

    def test_alias_scope(self):
        def row(**kw):
            return proxy.project(json.dumps(self.event | kw))
        alias = row()["session_alias"]
        self.assertEqual(alias, row(event="security.session.terminated")["session_alias"])
        self.assertNotEqual(alias, row(channel="telegram")["session_alias"])
        self.assertNotEqual(alias, row(conversation_id="b"*32)["session_alias"])
        self.assertNotIn("session_alias", row(conversation_id=None))
        self.assertNotIn("score", row(score="private"))
        self.assertIsNone(row(event="private"))
        self.assertIsNone(row(channel="private"))
        self.assertIsNone(proxy.project("not-json"))

    def test_policy(self):
        self.assertEqual(self.client.get(self.url, params=self.params).status_code, 401)
        for change, status in [({"query": '{service="keycloak"}'}, 403),
                               ({"query": proxy.SELECTOR + " | json"}, 403),
                               ({"end": "2026-01-03T00:00:00Z"}, 400),
                               ({"url": "private"}, 400), ({"limit": -1}, 400)]:
            response = self.client.get(self.url, headers=self.headers, params=self.params | change)
            self.assertEqual(response.status_code, status)
        self.assertEqual(self.client.post(self.url, headers=self.headers).status_code, 405)

    @patch.object(proxy, "grafana_headers", return_value={})
    @patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock)
    def test_projection(self, get, headers):
        stream = dict(stream={"secret": "private"},
                      values=[["1767225600000000000", json.dumps(self.event), {"x": "private"}]])
        get.return_value = httpx.Response(200, request=httpx.Request("GET", "http://test"),
            json=dict(status="success", data=dict(resultType="streams", result=[stream])))
        response = self.client.get(self.url, params=self.params, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("session_alias", response.text)
        self.assertNotIn("private", response.text)
        self.assertNotIn("a"*32, response.text)
        self.assertEqual(get.call_args.kwargs["params"]["limit"], 100)
        self.assertEqual(get.call_args.kwargs["params"]["query"], proxy.LOGQL)
        get.return_value = httpx.Response(500, request=httpx.Request("GET", "http://test"), text="private")
        response = self.client.get(self.url, params=self.params, headers=self.headers)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("private", response.text)
