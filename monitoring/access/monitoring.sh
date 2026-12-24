#!/bin/bash
set -euo pipefail
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
lib=$(dirname "$(realpath "$0")")
source "$lib/auth.sh"
source "$lib/roles.sh"
source "$lib/audit.sh"

status() {
    python3 -I - <<'PY'
from urllib.request import urlopen
import sys
ok = True
for name, path in [('Grafana','3000/api/health'), ('Prometheus','9090/-/ready'), ('HolmesGPT','5050/readyz')]:
    try:
        with urlopen('http://127.0.0.1:' + path, timeout=3) as response:
            print(name, 'HTTP', response.status)
    except OSError:
        print(name, 'недоступен')
        ok = False
sys.exit(0 if ok else 1)
PY
}

alerts() {
    python3 -I - <<'PY'
import json
from urllib.request import urlopen
try:
    with urlopen('http://127.0.0.1:9090/api/v1/alerts', timeout=5) as response:
        alerts = json.load(response)['data']['alerts']
    print('Активных алертов', len(alerts))
    for a in alerts:
        print(repr(a['labels'].get('alertname')), repr(a['state']))
except (OSError, ValueError, KeyError, TypeError):
    raise SystemExit('Не удалось получить алерты Prometheus.')
PY
}

investigate() {
    local question
    read -r -p 'Вопрос HolmesGPT (расходует токены, Enter для отмены) > ' question || return 1
    [[ -n "$question" ]] || return 1
    if [[ -f /demo/access/demo.sh ]]; then echo 'В демо обращения к модели отключены.'; return 1; fi
    # Передаём вопрос через stdin, чтобы он не попал в список процессов.
    python3 -I -c 'import runpy,sys; path=sys.argv[1]; sys.argv=[path,sys.stdin.read()]; runpy.run_path(path,run_name="__main__")' "$lib/ask.py" <<< "$question"
}

dispatch() {
    local action=$1
    role=$(role_for "$identity") || return 1
    if ! allowed "$role" "$action"; then
        audit "$action" denied
        echo "Доступ запрещён ($identity, $role)." >&2
        return 3
    fi
    case "$action" in
        whoami) echo "$identity — $role" ;;
        grafana) echo 'http://127.0.0.1:3000/ — вход через Grafana' ;;
        status) status ;;
        alerts) alerts ;;
        investigate) investigate ;;
        members) getent group monitoring_viewer monitoring_analyst monitoring_admin ;;
        *) return 2 ;;
    esac
}

run_action() {
    local rc
    case "$1" in
        whoami|grafana|status|alerts|investigate|members) ;;
        *) echo 'Неизвестное действие.' >&2; return 2 ;;
    esac
    if dispatch "$1"; then
        audit "$1" ok
    else
        rc=$?
        if [[ $rc != 3 ]]; then audit "$1" error; fi
        return "$rc"
    fi
}

if (( $# )); then
    [[ $# == 1 ]] || exit 2
    run_action "$1"
    exit
fi
actions=(whoami status grafana alerts investigate members)
titles=('Моя роль' 'Состояние сервисов' 'Адрес Grafana' 'Алерты Prometheus' 'Расследование HolmesGPT' 'Состав групп')
# Для вызовов из скриптов и тестов оставляем обычный построчный вывод.
interactive=false
if [[ -t 0 && -t 1 && ${TERM:-dumb} != dumb ]]; then
    interactive=true
    trap 'printf "\033[0m\033[?25h\033[?1049l"' EXIT
    trap 'exit 130' INT TERM HUP
    printf '\033[?1049h'
fi

accent='' muted='' selected='' normal='' gold=''
if $interactive && [[ -z ${NO_COLOR:-} ]]; then
    accent=$'\e[1;96m'
    muted=$'\e[90m'
    selected=$'\e[1;30;106m'
    normal=$'\e[0m'
    gold=$'\e[1;93m'
elif $interactive; then
    selected=$'\e[7m'
    normal=$'\e[0m'
fi

# Внутри рамки ширину считаем по символам, а не по байтам UTF-8.
line() {
    local label=$1 style=${2:-} space
    label=${label:0:width}
    space=$((width - ${#label}))
    printf '%s│%s%s%s%*s%s%s│%s\n' "$muted" "$normal" "$style" "$label" "$space" '' "$normal" "$muted" "$normal"
}

screen() {
    local rows=24 cols=70
    if $interactive; then
        printf '\033[?25l\033[H\033[2J'
        read -r rows cols < <(stty size 2>/dev/null) || { rows=24; cols=70; }
    fi
    (( cols > 0 )) || cols=70
    width=$((cols > 66 ? 62 : cols - 3))
    (( width > 0 )) || width=1
    printf -v bar '%*s' "$width" ''
    bar=${bar// /─}
    printf '%s╭%s╮%s\n' "$muted" "$bar" "$normal"
    if [[ $1 == menu ]] && (( rows >= 20 && width >= 45 )); then
        line '  █\/█  ▄▀▀▄  ▀█▀     MAI  /  MONITORING' "$accent"
        line '  █  █  █▀▀█  ▄█▄     Консоль мониторинга' "$accent"
    else
        line '  MAI  /  MONITORING' "$accent"
    fi
    line "  $identity   ·   ${role^^}"
    if [[ -f /demo/access/demo.sh ]]; then
        line '  ДЕМО   ·   без сети' "$gold"
    fi
    printf '%s├%s┤%s\n' "$muted" "$bar" "$normal"
}

bottom() { printf '%s╰%s╯%s\n' "$muted" "$bar" "$normal"; }

focus=0
while true; do
    role=$(role_for "$identity")
    if [[ $role == none ]]; then
        audit menu denied
        echo 'Доступ запрещён. Роль не назначена.' >&2
        exit 3
    fi
    visible=()
    for i in "${!actions[@]}"; do
        if allowed "$role" "${actions[i]}"; then visible+=("$i"); fi
    done
    total=${#visible[@]}
    (( focus < total )) || focus=0
    screen menu
    for i in "${visible[@]}"; do
        if [[ $i == "${visible[focus]}" ]]; then
            line "  ▸  $((i+1))   ${titles[i]}" "$selected"
        else
            line "     $((i+1))   ${titles[i]}"
        fi
    done
    bottom
    if $interactive; then
        printf '  ↑ ↓  Выбор    Enter  Открыть    0  Выход\n'
        IFS= read -rsn1 choice || break
        if [[ $choice == $'\e' ]]; then
            seq=''
            IFS= read -rsn2 -t 0.2 seq || :
            case "$seq" in
                '[A'|OA) focus=$(((focus+total-1)%total)) ;;
                '[B'|OB) focus=$(((focus+1)%total)) ;;
            esac
            continue
        fi
        [[ -n $choice ]] || choice=$((visible[focus]+1))
    else
        echo '0. Выход'
        read -r choice || break
    fi
    case "$choice" in
        0|q|Q) break ;;
        [1-6]) idx=$((choice-1)) ;;
        *) continue ;;
    esac
    if allowed "$role" "${actions[idx]}"; then focus=$idx; fi
    screen action
    line "  ${titles[idx]}" "$accent"
    bottom
    printf '\n'
    if $interactive; then printf '\033[?25h'; fi
    run_action "${actions[idx]}" || :
    if $interactive; then
        printf '\n%s  ↵  Enter — вернуться в меню%s ' "$accent" "$normal"
        IFS= read -rs || break
    fi
done
audit menu logout
