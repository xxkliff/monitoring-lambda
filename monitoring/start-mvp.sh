#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
app=(docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml)
mon=(docker compose -f monitoring/compose.yaml -f monitoring/compose.access.yaml -f monitoring/compose.private.yaml --profile ai)
# Preserve existing runtime credentials across local container updates.
# Values never go to stdout, command-line arguments or project files.
bash monitoring/access/keycloak/start.sh
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8080/realms/mai-monitoring -o /dev/null
python3 monitoring/access/keycloak/register.py
python3 monitoring/access/keycloak/grafana.py
python3 monitoring/runtime.py app "${app[@]}"
python3 monitoring/runtime.py mon "${mon[@]}"
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8000/ready
echo
