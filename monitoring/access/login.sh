#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
venv="$HOME/.local/share/mai-monitoring/venv/bin/python"
if [[ -x "$venv" ]]; then exec "$venv" client/console.py; fi
if python3 -c 'import httpx' 2>/dev/null; then
    exec python3 client/console.py
fi
echo 'Для консоли нужен Python с httpx. Установите python3-httpx или используйте виртуальное окружение.' >&2
exit 1
