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
            for role in ("viewer", "analyst", "admin"):
                self.assertEqual(client.get("/me", headers=headers(role)).json(), {"role": role})

    def test_repeat_and_resolve(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(receiver, "DB", str(Path(tmp)/"test.db")),              patch.object(receiver.threading, "Thread"):
            receiver.start()
            item = dict(labels={"alertname":"MaiToolLoop"}, status="firing", fingerprint="a", startsAt="t")
            for state in ("firing", "firing", "resolved", "firing"):
                receiver.receive({"alerts":[dict(item, status=state)]})
            with receiver.closing(receiver.connect()) as db:
                self.assertEqual(db.execute("SELECT status FROM incidents").fetchall(), [("resolved",)])
