#!/usr/bin/env bash
# End-to-end clean-server deployment verification for MAI-Agent + Monitoring Stack.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"

echo "[1/6] Checking Docker & Compose prerequisites"
docker --version
docker compose version
docker info --format 'Docker Server: {{.ServerVersion}}'

echo "[2/6] Checking required Docker networks"
for net in monitoring mai-scrape; do
    docker network inspect "${net}" >/dev/null 2>&1 || docker network create "${net}"
done

echo "[3/6] Checking secrets directory and alert configuration"
test -d "${HOME}/.config/mai-monitoring/secrets" || {
    echo "ERROR: Run python3 monitoring/runtime.py first to initialize secrets" >&2
    exit 1
}
python3 monitoring/alerts/configure.py

echo "[4/6] Checking HTTP readiness and /metrics authentication"
curl -fsS http://127.0.0.1:8000/ready >/dev/null
METRICS_CODE="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/metrics)"
test "${METRICS_CODE}" = "401" || { echo "ERROR: /metrics returned ${METRICS_CODE}, expected 401" >&2; exit 1; }
EDGE_CODE="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5173/metrics)"
test "${EDGE_CODE}" = "404" || { echo "ERROR: frontend /metrics returned ${EDGE_CODE}, expected 404" >&2; exit 1; }

echo "[5/6] Verifying network isolation from backend container"
BACKEND_CID="$(docker compose ps -q backend)"
test -n "${BACKEND_CID}"
docker exec "${BACKEND_CID}" python -c "
import socket, sys
for host, port in [('loki', 3100), ('receiver', 8081), ('grafana', 3000), ('holmes-proxy', 8082)]:
    try:
        socket.create_connection((host, port), timeout=1).close()
        print('FAIL: reachable', host, port)
        sys.exit(1)
    except OSError:
        pass
print('Network isolation OK')
"

echo "[6/6] Verifying holmes-proxy read-only policy"
PROXY_CID="$(docker compose -f monitoring/compose.yaml ps -q holmes-proxy)"
if [ -n "${PROXY_CID}" ]; then
    docker exec "${PROXY_CID}" python -c "
import urllib.request, urllib.error, sys
for url, expected in [
    ('http://127.0.0.1:8082/healthz', 200),
    ('http://127.0.0.1:8082/grafana/api/datasources/proxy/uid/loki/loki/api/v1/query', 403),
    ('http://127.0.0.1:8082/prometheus/api/v1/query?query=%7B__name__%3D~%22.%2B%22%7D', 403),
]:
    try:
        code = urllib.request.urlopen(url, timeout=5).status
    except urllib.error.HTTPError as e:
        code = e.code
    if code != expected:
        print('FAIL:', url, code, '!=', expected)
        sys.exit(1)
print('holmes-proxy policy OK')
"
fi

echo "CLEAN DEPLOY VERIFICATION PASSED"
