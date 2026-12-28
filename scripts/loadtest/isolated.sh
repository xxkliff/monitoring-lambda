set -eu
cd "$(dirname "$0")"
name=mai-bench-$$
docker network create --internal "$name" >/dev/null
cleanup() {
  docker rm -f "$name-api" "$name-db" "$name-cache" >/dev/null 2>&1 || true
  docker network rm "$name" >/dev/null
}
trap cleanup EXIT
export POSTGRES_PASSWORD=$(openssl rand -hex 16)
docker run -d --network "$name" --name "$name-db" --network-alias db --tmpfs /var/lib/postgresql/data --memory 512m -e POSTGRES_PASSWORD pgvector/pgvector:pg16 >/dev/null
docker run -d --network "$name" --name "$name-cache" --network-alias cache --memory 128m redis:7-alpine >/dev/null
export DATABASE_URL="postgresql+psycopg://postgres:$POSTGRES_PASSWORD@db/postgres"
for i in {1..30}; do docker exec "$name-db" pg_isready -h 127.0.0.1 -U postgres >/dev/null && break; sleep 1; done
docker run -d --network "$name" --name "$name-api" --network-alias api --cpus 2 --memory 1g -e DATABASE_URL -e REDIS_URL=redis://cache:6379/0 -v "$PWD/isolated.py:/app/isolated.py:ro" --entrypoint sh mai-agent-backend:latest -c 'alembic upgrade head && python isolated.py' >/dev/null
trap 'docker logs "$name-api" 2>&1 | grep -E "Error:|Exception:|TimeoutError" |cut -c1-130 |sort|uniq -c|head; cleanup' EXIT
docker run --rm --network "$name" --cpus 1 --memory 512m -v "$PWD/isolated.py:/app/isolated.py:ro" --entrypoint python mai-agent-backend:latest -u isolated.py run
docker exec "$name-cache" redis-cli dbsize
