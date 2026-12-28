#!/usr/bin/env bash
# Generate a local self-signed TLS certificate for development/staging edge-proxy checks.
set -euo pipefail

TLS_DIR="${TLS_DIR:-${HOME}/.config/mai-monitoring/tls}"
umask 077
mkdir -p "${TLS_DIR}"
chmod 700 "${TLS_DIR}"

if [ -f "${TLS_DIR}/fullchain.pem" ] && [ -f "${TLS_DIR}/privkey.pem" ]; then
    echo "[tls] Certificates already exist in ${TLS_DIR}; skipping."
    exit 0
fi

openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
    -keyout "${TLS_DIR}/privkey.pem" \
    -out "${TLS_DIR}/fullchain.pem" \
    -subj "/CN=localhost/O=MAI Monitoring Lab" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"

chmod 600 "${TLS_DIR}/privkey.pem"
chmod 644 "${TLS_DIR}/fullchain.pem"
echo "[tls] Generated local TLS certificate in ${TLS_DIR}"
