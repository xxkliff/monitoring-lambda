#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
app=(docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml)
mon=(docker compose -f monitoring/compose.yaml -f monitoring/compose.access.yaml -f monitoring/compose.private.yaml --profile ai)
python3 monitoring/runtime.py
unset LLM_API_KEY MAI_API_KEY GRAFANA_API_KEY
bash monitoring/access/keycloak/start.sh
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8080/realms/mai-monitoring -o /dev/null
python3 monitoring/access/keycloak/register.py
python3 monitoring/access/keycloak/grafana.py
"${app[@]}" up -d
"${mon[@]}" up -d --wait --wait-timeout 180
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8000/ready
echo
