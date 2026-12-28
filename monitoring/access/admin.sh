#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $EUID == 0 ]] || { echo 'Управлять группами может только системный администратор.' >&2; exit 1; }
lib=$(dirname "$(realpath "$0")")
source "$lib/roles.sh"
source "$lib/audit.sh"
uid=${SUDO_UID:-0}
identity=$(id -un "$uid")
role=sysadmin
usage() {
    echo 'monitoring-admin set LOGIN viewer|analyst|admin'
    echo 'monitoring-admin show LOGIN | monitoring-admin revoke LOGIN'
    exit 2
}
[[ $# -ge 2 && $2 =~ ^[a-z_][a-z0-9_-]*$ ]] || usage
user=$2
getent -s files passwd "$user" >/dev/null || { echo 'Нет такого локального пользователя.' >&2; exit 1; }
case "$1" in
    show) [[ $# == 2 ]] || usage; echo "$user — $(role_for "$user")"; exit ;;
    set) [[ $# == 3 && $3 =~ ^(viewer|analyst|admin)$ ]] || usage; target=$3 ;;
    revoke) [[ $# == 2 ]] || usage; target=none ;;
    *) usage ;;
esac
exec 9>/run/mai-monitoring.lock
flock 9
trap 'audit "change target=$user requested=$target" error' ERR
groups=$(id -nG "$user")
for r in viewer analyst admin; do
    if [[ "$r" != "$target" && " $groups " == *" monitoring_$r "* ]]; then
        gpasswd -d "$user" "monitoring_$r" >/dev/null
    fi
done
if [[ "$target" != none && " $groups " != *" monitoring_$target "* ]]; then
    gpasswd -a "$user" "monitoring_$target" >/dev/null
fi
[[ $(role_for "$user") == "$target" ]]
audit "change target=$user requested=$target" ok
echo "$user — $target"
