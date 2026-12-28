#!/bin/bash
set -euo pipefail
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
[[ $EUID == 0 ]] || { echo 'Запустите sudo bash access/setup.sh' >&2; exit 1; }
src=$(dirname "$(realpath "$0")")
dest=/usr/local/lib/mai-monitoring
for cmd in python3 flock groupadd gpasswd logger getent; do
    command -v "$cmd" >/dev/null || { echo "Требуется $cmd" >&2; exit 1; }
done
for file in "$src"/{monitoring,admin,auth,roles,audit}.sh; do bash -n "$file"; done
install -d -m 0755 "$dest" /usr/local/bin /usr/local/sbin
install -m 0644 "$src"/{auth,roles,audit}.sh "$src/../holmes/ask.py" "$dest/"
install -m 0755 "$src"/{monitoring,admin}.sh "$dest/"
for role in viewer analyst admin; do
    groupadd -f "monitoring_$role"
done
ln -sfn "$dest/monitoring.sh" /usr/local/bin/monitoring
ln -sfn "$dest/admin.sh" /usr/local/sbin/monitoring-admin
echo 'Группы и команды установлены. Роли пользователям автоматически не выдавались.'
