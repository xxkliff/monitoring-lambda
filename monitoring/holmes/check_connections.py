"""Run inside Holmes: check integrations without any LLM call."""
import json
import os
import urllib.request
from start import load_credentials, check_policy

load_credentials()
check_policy()


def get(url, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=15) as r:
        return json.load(r)


prom = get("http://prometheus:9090/api/v1/query?query=up")
assert prom["status"] == "success" and prom["data"]["result"], "Prometheus has no up metrics"
print("Prometheus: OK, up series:", len(prom["data"]["result"]))
headers = {"Authorization": "Bearer " + os.environ["GRAFANA_API_KEY"]}
dashboards = get("http://grafana:3000/api/search?type=dash-db", headers)
assert isinstance(dashboards, list)
print("Grafana: OK, visible dashboards:", len(dashboards))
if dashboards:
    get("http://grafana:3000/api/dashboards/uid/" + dashboards[0]["uid"], headers)
    print("Grafana dashboard read: OK")
get("http://localhost:5050/healthz")
info = get("http://localhost:5050/api/info?detail=full")
active = [t for t in info["toolsets"] if t["status"].lower() == "enabled"]
names = {t["name"] for t in active}
assert names == {"prometheus/metrics", "grafana/dashboards"}, f"Unexpected active toolsets: {names}"
assert {t["name"]:t["tool_count"] for t in active} == {"prometheus/metrics":8, "grafana/dashboards":4}
print("Active Holmes integrations:", ", ".join(sorted(names)))
print("Holmes HTTP: OK. No model request was made.")
