# Записываем только действие и результат. Тексты вопросов сюда не попадают.
audit() {
    local event="uid=$uid user=$identity role=$role action=$1 result=$2"
    if [[ -S /dev/log ]] && logger --socket-errors=on -t mai-monitoring -- "$event"; then
        return 0
    fi
    echo "[audit stderr] $event" >&2
}
