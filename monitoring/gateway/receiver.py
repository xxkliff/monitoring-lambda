"""Internal Alertmanager inbox. No browser endpoint or public port."""
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException

app = FastAPI()
DB = os.getenv("INCIDENT_DB", "/data/events.db")
NAMES = {"MaiLLMHighLatency", "MaiLLMErrorRate", "MaiLLMUnavailable", "MaiHTTPHighLatency", "MaiHTTPOverload",
         "MaiAgentDown", "MaiTrafficSpike", "MaiHighErrorRate", "MaiToolLoop", "MaiChatRateLimited",
         "MaiTokenBudgetExceeded", "MaiSessionTerminated"}
AI = os.getenv("AUTO_INVESTIGATE") == "1"


def connect():
    return sqlite3.connect(DB, timeout=5)


@app.on_event("startup")
def start():
    with closing(connect()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS incidents (
          id TEXT PRIMARY KEY, created INTEGER, name TEXT, status TEXT,
          state TEXT, summary TEXT DEFAULT '')""")
        db.execute("UPDATE incidents SET state='interrupted' WHERE state='running'")
    threading.Thread(target=worker, daemon=True).start()


@app.post("/events")
def receive(payload: dict):
    with closing(connect()) as db, db:
        for item in payload.get("alerts", []):
            name = item.get("labels", {}).get("alertname")
            status = item.get("status")
            if name not in NAMES or status not in ("firing", "resolved"):
                continue
            if not item.get("fingerprint") or not item.get("startsAt"):
                raise HTTPException(422, "Missing alert identity")
            key = item["fingerprint"] + ":" + item["startsAt"]
            db.execute("""INSERT INTO incidents(id,created,name,status,state) VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET status=excluded.status
                WHERE incidents.status != 'resolved'""",
                (key, int(time.time()), name, status, "pending" if status=="firing" else "skipped"))
    return {"accepted": True}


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
    req = Request("http://holmes:5050/api/chat", json.dumps({"ask":prompt, "stream":False}).encode(),
                  {"Content-Type":"application/json"})
    with urlopen(req, timeout=180) as response:
        return json.load(response)["analysis"][:6000]


def worker():
    next_ai = 0
    while True:
        time.sleep(2)
        with closing(connect()) as db, db:
            row = db.execute("SELECT id,name FROM incidents WHERE state='pending' AND status='firing' ORDER BY created LIMIT 1").fetchone()
            if not row:
                continue
            key, name = row
            db.execute("UPDATE incidents SET state='running' WHERE id=?", (key,))
        counts = evidence()
        summary = json.dumps(counts)
        state = "metrics_only"
        if AI and time.monotonic() >= next_ai:
            next_ai = time.monotonic() + int(os.getenv("AI_INVESTIGATION_COOLDOWN", "300"))
            try:
                summary = investigate(name, counts)
                state = "analyzed"
            except Exception:
                state = "ai_unavailable"
        with closing(connect()) as db, db:
            db.execute("UPDATE incidents SET state=?,summary=? WHERE id=?", (state, summary, key))
        print(json.dumps({"event":"incident.processed", "alert":name, "state":state}), flush=True)
