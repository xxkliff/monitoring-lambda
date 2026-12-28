#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
if (( $# )); then
    [[ $# == 1 && $1 =~ ^(viewer|analyst|admin)$ ]] || { echo 'bash access/demo.sh [viewer|analyst|admin]'; exit 2; }
    tty_args=(-i)
    if [[ -t 0 && -t 1 ]]; then tty_args=(-it); fi
    docker run --rm "${tty_args[@]}" --network none -v "$PWD/access:/demo/access:ro" \
        -v "$PWD/holmes/ask.py:/demo/holmes/ask.py:ro" mai-agent-backend bash -euc '
        bash /demo/access/setup.sh >/dev/null
        useradd -M employee01
        /usr/local/sbin/monitoring-admin set employee01 "$1"
        echo "Учебный режим без сети. Сервисы недоступны, токены не расходуются."
        exec runuser -u employee01 -- /usr/local/bin/monitoring
    ' demo "$1"
    exit
fi
docker run --rm -i --network none -v "$PWD/access:/demo/access:ro" \
    -v "$PWD/holmes/ask.py:/demo/holmes/ask.py:ro" mai-agent-backend bash -seu <<'DEMO'
export PATH=/usr/local/bin:/usr/local/sbin:$PATH
bash /demo/access/setup.sh
bash /demo/access/setup.sh >/dev/null
useradd -M employee01
as_employee() { runuser -u employee01 -- /usr/local/bin/monitoring "$@"; }
denied() {
    local rc=0
    as_employee "$@" || rc=$?
    [[ $rc == 3 ]] || exit 1
}
denied whoami
for role in viewer analyst admin; do
    monitoring-admin set employee01 "$role"
    [[ $(as_employee whoami) == "employee01 — $role" ]]
    as_employee <<< 0
    if [[ $role == viewer ]]; then
        denied investigate
        USER=root ROLE=admin denied members
    fi
    if [[ $role == analyst ]]; then denied members; fi
done
as_employee members
monitoring-admin revoke employee01
denied status
echo 'OK — выдача, смена, проверка и отзыв ролей прошли успешно.'
DEMO
