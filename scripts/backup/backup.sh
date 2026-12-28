#!/usr/bin/env bash
# Atomic backup for MAI-Agent PostgreSQL databases and monitoring SQLite incidents DB.
set -euo pipefail

BACKUP_ROOT="${BACKUP_ROOT:-${HOME}/.local/share/mai-monitoring/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
POSTGRES_SERVICE="${POSTGRES_SERVICE:-postgres}"
POSTGRES_USER="${POSTGRES_USER:-mai_agent}"
DATABASES="${BACKUP_DATABASES:-mai_backend mai_agent mai_fis_gia}"
MONITORING_COMPOSE="${MONITORING_COMPOSE:-monitoring/compose.yaml}"

umask 077
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="${BACKUP_ROOT}/${STAMP}"
mkdir -p "${DEST}"

echo "[backup] Target directory: ${DEST}"

for db in ${DATABASES}; do
    echo "[backup] Dumping PostgreSQL database: ${db}"
    docker compose exec -T "${POSTGRES_SERVICE}" \
        pg_dump -U "${POSTGRES_USER}" -d "${db}" --format=custom --no-owner --no-acl \
        > "${DEST}/${db}.dump"
done

if docker compose -f "${MONITORING_COMPOSE}" ps -q receiver >/dev/null 2>&1 && \
   [ -n "$(docker compose -f "${MONITORING_COMPOSE}" ps -q receiver)" ]; then
    echo "[backup] Backing up SQLite incidents database (/data/events.db)"
    docker compose -f "${MONITORING_COMPOSE}" exec -T receiver python -c '
import sqlite3, sys
src = sqlite3.connect("file:/data/events.db?mode=ro", uri=True)
dst = sqlite3.connect("/tmp/events.backup.db")
with dst:
    src.backup(dst)
src.close()
dst.close()
with open("/tmp/events.backup.db", "rb") as f:
    sys.stdout.buffer.write(f.read())
' > "${DEST}/events.db"
    docker compose -f "${MONITORING_COMPOSE}" exec -T receiver rm -f /tmp/events.backup.db
else
    echo "[backup] Receiver container is not running; skipping events.db"
fi

(
    cd "${DEST}"
    sha256sum * > SHA256SUMS
)
chmod 600 "${DEST}"/*

if [ "${RETENTION_DAYS}" -gt 0 ]; then
    find "${BACKUP_ROOT}" -mindepth 1 -maxdepth 1 -type d -mtime "+${RETENTION_DAYS}" -exec rm -rf {} +
fi

echo "[backup] Completed successfully: ${DEST}"
