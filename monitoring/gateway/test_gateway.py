import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import api
import receiver


class GatewayTests(unittest.TestCase):
    def test_role_boundary(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        def headers(role, aud="monitoring-api"):
            claims = dict(iss=api.ISSUER, sub="test", iat=int(time.time()), exp=int(time.time())+60,
                          aud=aud, typ="Bearer", azp="monitoring-cli", monitoring_roles=[role])
            return {"Authorization": "Bearer " + jwt.encode(claims, key, algorithm="RS256")}

        with TestClient(api.app) as client, patch.object(api.KEYS, "get_signing_key_from_jwt",
                return_value=SimpleNamespace(key=key.public_key())):
            self.assertEqual(client.get("/reports").status_code, 401)
            self.assertEqual(client.get("/reports", headers=headers("viewer")).status_code, 403)
            self.assertEqual(client.get("/me", headers=headers("unknown")).status_code, 403)
            self.assertEqual(client.get("/me", headers=headers("admin", "wrong")).status_code, 401)
            for role in ("viewer", "analyst", "admin", "ops_admin", "superadmin"):
                self.assertEqual(client.get("/me", headers=headers(role)).json(), {"role": role})

    def test_repeat_and_resolve(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(receiver, "DB", str(Path(tmp)/"test.db")), \
             patch.object(receiver.threading, "Thread"):
            receiver.start()
            item = dict(labels={"alertname":"MaiToolLoop"}, status="firing", fingerprint="a", startsAt="t")
            for state in ("firing", "firing", "resolved", "firing"):
                receiver.ingest({"alerts":[dict(item, status=state)]})
            with receiver.closing(receiver.connect()) as db:
                self.assertEqual(db.execute("SELECT status FROM incidents").fetchall(), [("resolved",)])

    def test_receiver_auth_and_size_limit(self):
        token = "a" * 40
        with tempfile.TemporaryDirectory() as tmp, patch.object(receiver, "DB", str(Path(tmp)/"test.db")), \
             patch.object(receiver.threading, "Thread"), \
             patch.dict("os.environ", {"RECEIVER_TOKEN": token}, clear=False):
            with TestClient(receiver.app) as client:
                body = {"alerts": [dict(labels={"alertname": "MaiToolLoop"}, status="firing",
                                        fingerprint="fp1", startsAt="2026-12-28T00:00:00Z")]}
                self.assertEqual(client.post("/events", json=body).status_code, 401)
                self.assertEqual(
                    client.post("/events", json=body, headers={"Authorization": "Bearer wrong"}).status_code,
                    401,
                )
                ok = client.post("/events", json=body, headers={"Authorization": "Bearer " + token})
                self.assertEqual(ok.status_code, 200)
                huge = b'{"alerts":"' + b"x" * (receiver.MAX_BODY_BYTES + 16) + b'"}'
                too_big = client.post(
                    "/events",
                    content=huge,
                    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                )
                self.assertEqual(too_big.status_code, 413)

    def test_missing_credentials(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(TestClient(api.app).get("/metrics").status_code, 401)
            self.assertEqual(TestClient(receiver.app).post("/events", json={}).status_code, 401)

    def test_revocation_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "revoked.json"
            with patch.object(api, "REVOKED_FILE", str(path)):
                for content in (None, "{", "[]", '{"x": false}'):
                    if content is not None:
                        path.write_text(content)
                    with self.assertRaises(api.HTTPException) as exc:
                        api._is_revoked("x", 10)
                    self.assertEqual(exc.exception.status_code, 503)
                path.write_text('{"x": 10}')
                self.assertTrue(api._is_revoked("x", 10))
                self.assertFalse(api._is_revoked("x", 11))

    def test_metrics_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics"
            path.write_text("a" * 40)
            with patch.dict("os.environ", {"METRICS_TOKEN_FILE": str(path)}):
                client = TestClient(api.app)
                for token, code in (("wrong", 401), ("a" * 40, 200)):
                    response = client.get("/metrics", headers={"Authorization": "Bearer " + token})
                    self.assertEqual(response.status_code, code)
