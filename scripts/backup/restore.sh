#!/usr/bin/env bash
# Verify checksums and restore PostgreSQL databases (and optionally events.db).
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: $0 <backup_dir> [--verify-only]" >&2
    exit 2
fi

SRC="$1"
VERIFY_ONLY="${2:-}"
POSTGRES_SERVICE="${POSTGRES_SERVICE:-postgres}"
POSTGRES_USER="${POSTGRES_USER:-mai_agent}"
DATABASES="${BACKUP_DATABASES:-mai_backend mai_agent mai_fis_gia}"
MONITORING_COMPOSE="${MONITORING_COMPOSE:-monitoring/compose.yaml}"

if [ ! -d "${SRC}" ] || [ ! -f "${SRC}/SHA256SUMS" ]; then
    echo "[restore] Invalid backup directory: ${SRC}" >&2
    exit 1
fi

echo "[restore] Verifying SHA-256 checksums in ${SRC}"
(
    cd "${SRC}"
    sha256sum -c SHA256SUMS
)

if [ "${VERIFY_ONLY}" = "--verify-only" ]; then
    for db in ${DATABASES}; do
        if [ -f "${SRC}/${db}.dump" ]; then
            docker compose exec -T "${POSTGRES_SERVICE}" pg_restore --list < "${SRC}/${db}.dump" >/dev/null
            echo "[restore] Verified dump structure: ${db}.dump"
        fi
    done
    echo "[restore] Verification passed (no data modified)."
    exit 0
fi

for db in ${DATABASES}; do
    if [ -f "${SRC}/${db}.dump" ]; then
        echo "[restore] Restoring PostgreSQL database: ${db}"
        docker compose exec -T "${POSTGRES_SERVICE}" \
            pg_restore -U "${POSTGRES_USER}" -d "${db}" --clean --if-exists --no-owner --no-acl \
            < "${SRC}/${db}.dump"
    fi
done

if [ -f "${SRC}/events.db" ] && [ -n "$(docker compose -f "${MONITORING_COMPOSE}" ps -q receiver 2>/dev/null || true)" ]; then
    echo "[restore] Restoring SQLite incidents database (/data/events.db)"
    docker compose -f "${MONITORING_COMPOSE}" stop receiver
    docker compose -f "${MONITORING_COMPOSE}" run --rm -T --no-deps --entrypoint sh receiver -c 'cat > /data/events.db' < "${SRC}/events.db"
    docker compose -f "${MONITORING_COMPOSE}" start receiver
fi

echo "[restore] Completed successfully from ${SRC}"
