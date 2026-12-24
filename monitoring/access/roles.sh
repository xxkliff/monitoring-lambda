# Для каждого действия запрашиваем актуальное членство по имени пользователя.
role_for() {
    local groups role
    groups=$(id -nG -- "$1") || return 1
    for role in admin analyst viewer; do
        if [[ " $groups " == *" monitoring_$role "* ]]; then
            echo "$role"
            return
        fi
    done
    echo none
}

allowed() {
    case "$1:$2" in
        viewer:whoami|viewer:status|viewer:grafana|viewer:alerts) return 0 ;;
        analyst:whoami|analyst:status|analyst:grafana|analyst:alerts|analyst:investigate) return 0 ;;
        admin:whoami|admin:status|admin:grafana|admin:alerts|admin:investigate|admin:members) return 0 ;;
        *) return 1 ;;
    esac
}
