#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
docker network inspect mai-scrape >/dev/null 2>&1 || docker network create mai-scrape
app=(docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml)
if [[ "${MAI_TLS:-1}" == 1 ]]; then
    bash monitoring/tls/generate-dev-certs.sh
    app+=(-f compose.tls.yaml)
fi
python3 monitoring/runtime.py
unset LLM_API_KEY MAI_API_KEY GRAFANA_API_KEY
bash monitoring/access/keycloak/start.sh
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8080/realms/mai-monitoring -o /dev/null
policy="$HOME/.config/mai-monitoring/realm-021.applied"
if [[ ! -e "$policy" ]]; then
    python3 monitoring/access/keycloak/register.py --migrate
    touch "$policy"
else
    python3 monitoring/access/keycloak/register.py
fi
python3 monitoring/access/keycloak/grafana.py
"${app[@]}" up -d --wait --wait-timeout 180
docker compose -f monitoring/compose.yaml -f monitoring/compose.access.yaml -f monitoring/compose.private.yaml \
    run -T --rm --no-deps -v monitoring-lab_revocation_data:/revocations access-api python /gateway/init_revocations.py
python3 monitoring/alerts/configure.py --start
if [[ "${MAI_TLS:-1}" == 1 ]]; then
    curl --cacert "$HOME/.config/mai-monitoring/tls/fullchain.pem" -fsS --retry 10 --retry-all-errors https://localhost:8443/ready
else
    curl -fsS --retry 10 --retry-all-errors http://localhost:8000/ready
fi
echo
