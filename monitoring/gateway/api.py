"""Local console API. A verified Keycloak access token is required for every operation."""
import json
import secrets
import os
from hashlib import sha256
from pathlib import Path
import sqlite3
from contextlib import closing
from urllib.request import urlopen

from uuid import UUID
import chat
import jwt
from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

ACCESS_REQUESTS = Counter("mai_access_requests_total", "Monitoring Access API decisions", ["action", "result"])
for _act in ("me", "alerts", "reports", "status", "chat", "chat_clear", "unknown"):
    for _res in ("ok", "denied", "unavailable"):
        ACCESS_REQUESTS.labels(action=_act, result=_res)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
ISSUER = os.getenv("KEYCLOAK_ISSUER", "http://localhost:8080/realms/mai-monitoring")
KEYS = jwt.PyJWKClient(
    os.getenv("KEYCLOAK_JWKS_URL", "http://keycloak:8080/realms/mai-monitoring/protocol/openid-connect/certs"),
    timeout=4,
)
REVOKED_FILE = os.getenv("REVOKED_SUBJECTS_FILE", "")
ROLE_PRIORITY = ("superadmin", "ops_admin", "admin", "analyst", "viewer")
ANALYST_ROLES = frozenset({"superadmin", "ops_admin", "admin", "analyst"})


def _is_revoked(subject: str, issued_at: int | float) -> bool:
    path = REVOKED_FILE or os.getenv("REVOKED_SUBJECTS_FILE", "")
    if not path:
        return False
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(503, "Revocation store unavailable") from None
    if not isinstance(data, dict) or any(type(v) is not int or v < 0 for v in data.values()):
        raise HTTPException(503, "Invalid revocation data")
    cutoff = data.get(subject)
    return isinstance(cutoff, (int, float)) and issued_at <= cutoff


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
    if _is_revoked(claims["sub"], claims["iat"]):
        raise HTTPException(401, "Access token revoked")
    roles = claims.get("monitoring_roles", [])
    if not isinstance(roles, list):
        raise HTTPException(403, "Invalid roles")
    role = next((r for r in ROLE_PRIORITY if r in roles), None)
    if not role:
        raise HTTPException(403, "Monitoring role required")
    return claims["sub"], role


@app.get("/metrics", include_in_schema=False)
def metrics_endpoint(request: Request) -> Response:
    try:
        token = Path(os.environ["METRICS_TOKEN_FILE"]).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError, KeyError):
        token = ""
    headers = request.headers.getlist("authorization")
    if (len(token) < 32 or len(headers) != 1 or not headers[0].isascii()
            or not secrets.compare_digest(headers[0], "Bearer " + token)):
        raise HTTPException(401, "Metrics token required")
    return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


@app.get("/{action}")
def read(action: str, request: Request):
    audit = {"event": "access", "action": action if action in ("me","alerts","reports","status") else "unknown",
             "result": "denied"}
    try:
        sub, role = identity(request.headers.get("authorization", ""))
        audit.update(subject=sha256(sub.encode()).hexdigest()[:24], role=role)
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
        elif action == "reports" and role in ANALYST_ROLES:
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
        ACCESS_REQUESTS.labels(action=audit["action"], result=audit["result"]).inc()
        print(json.dumps(audit), flush=True)


@app.post("/chat")
async def chat_request(request: Request):
    audit = {"event": "access", "action": "chat", "result": "denied"}
    try:
        sub, role = identity(request.headers.get("authorization", ""))
        audit.update(subject=sha256(sub.encode()).hexdigest()[:24], role=role)
        if role not in ANALYST_ROLES:
            raise HTTPException(403, "Analyst role required")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 10000:
                raise HTTPException(413, "Question too large")
            raw.extend(chunk)
        try:
            body = chat.Question.model_validate_json(raw)
        except ValueError:
            raise HTTPException(422, "Invalid question") from None
        result = await chat.ask(sub, body)
        audit["result"] = "ok"
        return result
    except HTTPException as exc:
        audit["status"] = exc.status_code
        raise
    finally:
        ACCESS_REQUESTS.labels(action=audit["action"], result=audit["result"]).inc()
        print(json.dumps(audit), flush=True)


@app.delete("/chat/{cid}")
async def clear_chat(cid: UUID, request: Request):
    audit = {"event": "access", "action": "chat_clear", "result": "denied"}
    try:
        sub, role = identity(request.headers.get("authorization", ""))
        audit.update(subject=sha256(sub.encode()).hexdigest()[:24], role=role)
        if role not in ANALYST_ROLES:
            raise HTTPException(403, "Analyst role required")
        chat.history.pop((sub, cid), None)
        audit["result"] = "ok"
        return {"cleared": True}
    except HTTPException as exc:
        audit["status"] = exc.status_code
        raise
    finally:
        ACCESS_REQUESTS.labels(action=audit["action"], result=audit["result"]).inc()
        print(json.dumps(audit), flush=True)
