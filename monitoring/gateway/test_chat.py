"""The optional live check spends model tokens. Key substitution is test-process only."""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import api
import chat


class ChatTests(unittest.TestCase):
    def setUp(self):
        chat.history.clear()
        chat.rates.clear()
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        keys = patch.object(api.KEYS, "get_signing_key_from_jwt",
                            return_value=SimpleNamespace(key=self.key.public_key()))
        keys.start()
        self.addCleanup(keys.stop)

    def headers(self, role="analyst", sub="synthetic"):
        now = int(time.time())
        claims = dict(iss=api.ISSUER, sub=sub, iat=now, exp=now+300, aud="monitoring-api",
                      typ="Bearer", azp="monitoring-cli", monitoring_roles=[role])
        return {"Authorization": "Bearer " + jwt.encode(claims, self.key, algorithm="RS256")}

    def test_reject_before_model(self):
        post = self.client.post
        self.assertEqual(post("/chat").status_code, 401)
        self.assertEqual(post("/chat", headers=self.headers("viewer")).status_code, 403)
        for data in [{"question":" "}, {"question":"q", "model":"other"}, {"question":"a"*1501}]:
            self.assertEqual(post("/chat", headers=self.headers(), json=data).status_code, 422)

    def test_context_clear_and_rate(self):
        h = self.headers()
        data = {"question":"Сводка"}
        response = httpx.Response(200, json={"analysis":"OK"}, request=httpx.Request("POST","http://test"))
        with patch.object(httpx.AsyncClient, "post", return_value=response) as model:
            first = self.client.post("/chat", headers=h, json=data)
            cid = first.json()["conversation"]
            follow = dict(question="Далее",conversation=cid)
            self.assertEqual(self.client.post("/chat", headers=self.headers("admin","other"), json=follow).status_code,410)
            self.assertEqual(self.client.post("/chat", headers=h, json=follow).status_code,200)
            self.assertEqual(model.call_args.kwargs["json"]["conversation_history"][-1]["content"],"OK")
            self.client.delete("/chat/"+cid,headers=h).raise_for_status()
            self.assertEqual(self.client.post("/chat",headers=h,json=follow).status_code,410)
            for _ in range(3):
                self.client.post("/chat",headers=h,json=data).raise_for_status()
            self.assertEqual(self.client.post("/chat",headers=h,json=data).status_code,429)
            self.assertEqual(model.call_count,5)

    def test_cross_turn_split_secret_blocked_by_dlp(self):
        h = self.headers()
        response = httpx.Response(200, json={"analysis": "OK"}, request=httpx.Request("POST", "http://test"))
        with patch.object(httpx.AsyncClient, "post", return_value=response):
            first = self.client.post("/chat", headers=h, json={"question": "sk-12345678"})
            self.assertEqual(first.status_code, 200)
            cid = first.json()["conversation"]
            second = self.client.post(
                "/chat",
                headers=h,
                json={"question": "90abcdef12345678", "conversation": cid},
            )
            self.assertEqual(second.status_code, 400)

    @unittest.skipUnless(os.getenv("LIVE_HOLMES") == "1", "uses model API")
    def test_grafana(self):
        r = self.client.post("/chat",headers=self.headers(),json={
            "question":"Инструментом Grafana прочитай mai-security. Верни название первой панели и её точный PromQL без пояснений."})
        r.raise_for_status()
        answer = r.json()["answer"]
        self.assertIn("Отклонённые сообщения за 5 минут", answer)
        self.assertIn('mai_messages_rate_limited_total{job="mai-agent"}[5m]', answer)
