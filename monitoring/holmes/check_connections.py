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


prom = get("http://holmes-proxy:8082/prometheus/api/v1/query?query=up")
assert prom["status"] == "success" and prom["data"]["result"], "Prometheus has no up metrics"
print("Prometheus: OK, up series:", len(prom["data"]["result"]))
import socket
assert not os.getenv("GRAFANA_API_KEY") and not os.path.exists("/run/secrets/grafana_api_key")
for host in ("prometheus", "grafana", "loki"):
    try:
        socket.getaddrinfo(host, None)
    except socket.gaierror:
        continue
    raise RuntimeError("Unexpected direct service discovery: " + host)
headers = {"Authorization": "Bearer " + os.environ["HOLMES_PROXY_TOKEN"]}
dashboards = get("http://holmes-proxy:8082/grafana/api/search?type=dash-db", headers)
assert isinstance(dashboards, list)
print("Grafana: OK, visible dashboards:", len(dashboards))
if dashboards:
    get("http://holmes-proxy:8082/grafana/api/dashboards/uid/" + dashboards[0]["uid"], headers)
    print("Grafana dashboard read: OK")
get("http://localhost:5050/healthz")
info = get("http://localhost:5050/api/info?detail=full")
active = [t for t in info["toolsets"] if t["status"].lower() == "enabled"]
names = {t["name"] for t in active}
assert names == {"prometheus/metrics", "grafana/dashboards", "grafana/loki"}, f"Unexpected active toolsets: {names}"
assert {t["name"]:t["tool_count"] for t in active} == {"prometheus/metrics":8, "grafana/dashboards":4, "grafana/loki":1}
print("Active Holmes integrations:", ", ".join(sorted(names)))
print("Holmes HTTP: OK. No model request was made.")
