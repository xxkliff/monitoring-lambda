#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
config="$HOME/.config/mai-monitoring"
mkdir -p "$config"
file="$config/keycloak.env"
if [[ ! -e "$file" ]]; then
    password=$(openssl rand -hex 20)
    (set -C; printf 'KC_BOOTSTRAP_ADMIN_USERNAME=admin\nKC_BOOTSTRAP_ADMIN_PASSWORD=%s\n' "$password" > "$file")
    unset password
fi
docker compose config -q
docker compose up -d
