"""Local console API. A verified Keycloak access token is required for every operation."""
import json
import sqlite3
from contextlib import closing
from urllib.request import urlopen

import jwt
from fastapi import FastAPI, HTTPException, Request

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
ISSUER = "http://localhost:8080/realms/mai-monitoring"
KEYS = jwt.PyJWKClient("http://keycloak:8080/realms/mai-monitoring/protocol/openid-connect/certs", timeout=4)


def identity(header):
    if not header.startswith("Bearer "):
        raise HTTPException(401, "Login required")
    token = header[7:]
    try:
        key = KEYS.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], issuer=ISSUER,
                            audience="monitoring-api", options={"require": ["exp", "iat", "sub"]})
    except (jwt.PyJWTError, ValueError, TypeError, OSError) as exc:
        raise HTTPException(401, "Invalid access token") from exc
    if claims.get("azp") != "monitoring-cli" or claims.get("typ") != "Bearer":
        raise HTTPException(401, "Wrong client or token type")
    roles = claims.get("monitoring_roles", [])
    role = next((r for r in ("admin", "analyst", "viewer") if r in roles), None)
    if not role:
        raise HTTPException(403, "Monitoring role required")
    return claims["sub"], role


@app.get("/{action}")
def read(action: str, request: Request):
    audit = {"event": "access", "action": action if action in ("me","alerts","reports","status") else "unknown",
             "result": "denied"}
    try:
        sub, role = identity(request.headers.get("authorization", ""))
        audit.update(subject=sub, role=role)
        if action == "me":
            data = {"role": role}
        elif action == "alerts":
            with urlopen("http://prometheus:9090/api/v1/alerts", timeout=5) as r:
                data = [{"alert": a["labels"]["alertname"], "state": a["state"]}
                        for a in json.load(r)["data"]["alerts"]]
        elif action == "status":
            data = {}
            for name, path in {"prometheus":"9090/-/ready", "grafana":"3000/api/health",
                               "alertmanager":"9093/-/ready", "holmes":"5050/healthz"}.items():
                try:
                    with urlopen("http://" + name + ":" + path, timeout=3) as r:
                        data[name] = r.status
                except OSError:
                    data[name] = "unavailable"
        elif action == "reports" and role in ("analyst", "admin"):
            with closing(sqlite3.connect("file:/data/events.db?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                data = [dict(row) for row in db.execute(
                    "SELECT datetime(created,'unixepoch') AS utc,name,status,state,summary "
                    "FROM incidents ORDER BY created DESC LIMIT 10")]
        else:
            raise HTTPException(403, "Access denied")
        audit["result"] = "ok"
        return data
    except (OSError, sqlite3.Error, ValueError) as exc:
        audit["result"] = "unavailable"
        raise HTTPException(503, "Service unavailable") from exc
    finally:
        print(json.dumps(audit), flush=True)
