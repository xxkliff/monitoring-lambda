"""Internal Alertmanager inbox. No browser endpoint or public port."""
import json
import os
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest, urlopen

from fastapi import FastAPI, HTTPException, Request

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
DB = os.getenv("INCIDENT_DB", "/data/events.db")
MAX_BODY_BYTES = 262_144
NAMES = {"MaiLLMHighLatency", "MaiLLMErrorRate", "MaiLLMUnavailable", "MaiHTTPHighLatency", "MaiHTTPOverload",
         "MaiToolErrorRate", "MaiModerationDegraded", "MaiContainerHighMemory",
         "MaiModerationWarnSpike", "MaiCadvisorDown",
         "MaiSessionCreationSpike", "MaiAccessDeniedSpike", "MaiHolmesDLPBlocked",
         "MaiAgentDown", "MaiTrafficSpike", "MaiHighErrorRate", "MaiToolLoop", "MaiChatRateLimited",
         "MaiTokenBudgetExceeded", "MaiSessionTerminated"}
AI = os.getenv("AUTO_INVESTIGATE") == "1"


def receiver_token() -> str:
    path = os.getenv("RECEIVER_TOKEN_FILE")
    if path:
        try:
            token = Path(path).read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return ""
    else:
        token = os.getenv("RECEIVER_TOKEN", "").strip()
    return token if token.isascii() and len(token) >= 32 and not any(c.isspace() for c in token) else ""


def _require_auth(request: Request) -> None:
    configured = bool(os.getenv("RECEIVER_TOKEN_FILE") or os.getenv("RECEIVER_TOKEN"))
    if not configured:
        return
    token = receiver_token()
    header = request.headers.get("authorization", "")
    if not token or not secrets.compare_digest(header, "Bearer " + token):
        raise HTTPException(401, "Unauthorized alert webhook")


def connect():
    return sqlite3.connect(DB, timeout=5)


def prune_incidents(db: sqlite3.Connection, now_ts: int | None = None) -> int:
    retention_days = max(1, int(os.getenv("INCIDENT_RETENTION_DAYS", "30")))
    max_rows = max(100, int(os.getenv("INCIDENT_MAX_ROWS", "10000")))
    cutoff = (int(time.time()) if now_ts is None else now_ts) - retention_days * 86400
    cur = db.execute("DELETE FROM incidents WHERE created < ?", (cutoff,))
    removed = cur.rowcount
    cur2 = db.execute(
        "DELETE FROM incidents WHERE id NOT IN (SELECT id FROM incidents ORDER BY created DESC LIMIT ?)",
        (max_rows,),
    )
    return removed + cur2.rowcount


@app.on_event("startup")
def start():
    with closing(connect()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS incidents (
          id TEXT PRIMARY KEY, created INTEGER, name TEXT, status TEXT,
          state TEXT, summary TEXT DEFAULT '')""")
        db.execute("UPDATE incidents SET state='interrupted' WHERE state='running'")
        prune_incidents(db)
    threading.Thread(target=worker, daemon=True).start()


def ingest(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(422, "Invalid alert payload")
    alerts = payload.get("alerts", [])
    if not isinstance(alerts, list):
        raise HTTPException(422, "Invalid alerts list")
    with closing(connect()) as db, db:
        for item in alerts:
            if not isinstance(item, dict):
                continue
            name = item.get("labels", {}).get("alertname") if isinstance(item.get("labels"), dict) else None
            status = item.get("status")
            if name not in NAMES or status not in ("firing", "resolved"):
                continue
            if not item.get("fingerprint") or not item.get("startsAt"):
                raise HTTPException(422, "Missing alert identity")
            key = str(item["fingerprint"]) + ":" + str(item["startsAt"])
            db.execute("""INSERT INTO incidents(id,created,name,status,state) VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET status=excluded.status
                WHERE incidents.status != 'resolved'""",
                (key, int(time.time()), name, status, "pending" if status == "firing" else "skipped"))
    return {"accepted": True}


@app.post("/events")
async def receive(request: Request):
    _require_auth(request)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "Alert payload too large")
        raw.extend(chunk)
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(422, "Invalid JSON") from exc
    return ingest(payload)


def evidence():
    # Only numeric counts cross the AI boundary, never raw lines or labels.
    result = {}
    for event in ("security.spam.detected", "security.session.terminated",
                  "agent.tool_loop.detected", "agent.token_budget.exceeded"):
        query = 'sum(count_over_time({service="mai-agent-backend"} | json | event="' + event + '" [10m]))'
        try:
            with urlopen("http://loki:3100/loki/api/v1/query?" + urlencode({"query":query}), timeout=4) as r:
                series = json.load(r)["data"]["result"]
                result[event] = int(float(series[0]["value"][1])) if series else 0
        except Exception:
            result[event] = None
    return result


def investigate(name, counts):
    prompt = ("Ответь по-русски как аналитик ИБ. Разбери алерт " + name +
              ". Используй только агрегаты Prometheus для job mai-agent и эти счётчики Loki "
              "за 10 минут (null означает недоступность): " + json.dumps(counts) +
              ". Укажи наблюдения, гипотезы, уверенность и безопасную проверку. "
              "Не выводи идентификаторы, персональные данные или секреты. Не выполняй изменений.")
    req = UrlRequest("http://holmes:5050/api/chat", json.dumps({"ask":prompt, "stream":False}).encode(),
                  {"Content-Type":"application/json"})
    with urlopen(req, timeout=180) as response:
        return json.load(response)["analysis"][:6000]


def can_investigate(history: deque[float], now: float, max_per_hour: int) -> bool:
    while history and history[0] <= now - 3600:
        history.popleft()
    return max_per_hour > 0 and len(history) < max_per_hour


def worker():
    next_ai = 0.0
    next_prune = time.monotonic() + 3600.0
    ai_history: deque[float] = deque()
    while True:
        time.sleep(2)
        if time.monotonic() >= next_prune:
            next_prune = time.monotonic() + 3600.0
            with closing(connect()) as db, db:
                prune_incidents(db)
        with closing(connect()) as db, db:
            row = db.execute("SELECT id,name FROM incidents WHERE state='pending' AND status='firing' ORDER BY created LIMIT 1").fetchone()
            if not row:
                continue
            key, name = row
            db.execute("UPDATE incidents SET state='running' WHERE id=?", (key,))
        counts = evidence()
        summary = json.dumps(counts)
        state = "metrics_only"
        now = time.monotonic()
        max_per_hour = int(os.getenv("AI_MAX_INVESTIGATIONS_PER_HOUR", "6"))
        if AI and now >= next_ai and can_investigate(ai_history, now, max_per_hour):
            next_ai = now + int(os.getenv("AI_INVESTIGATION_COOLDOWN", "300"))
            ai_history.append(now)
            try:
                summary = investigate(name, counts)
                state = "analyzed"
            except Exception:
                state = "ai_unavailable"
        with closing(connect()) as db, db:
            db.execute("UPDATE incidents SET state=?,summary=? WHERE id=?", (state, summary, key))
        print(json.dumps({"event":"incident.processed", "alert":name, "state":state}), flush=True)
