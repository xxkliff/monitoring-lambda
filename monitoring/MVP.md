# Локальный MVP для лаборатории

Используйте только синтетические данные. Режим Keycloak start-dev, HTTP и
локальные Docker-сети предназначены для однопользовательского стенда.
Команды выполняются из корня MAI-Agent в Ubuntu. Требуется Docker Compose
2.24.4 или новее, Python 3 с venv и OpenSSL.

## Чистая установка

Подготовьте .env по .env.example и задайте пароль Postgres и ключ модели.
Не перезаписывайте существующие настройки. Сборка backend создаёт локальный
образ mai-agent-backend:latest для сервисов мониторинга. Если имя проекта
переопределено, укажите для этих сервисов фактическое имя образа.

```bash
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
docker compose -f docker-compose.yml -f compose.logs.yml up -d --build
bash monitoring/access/keycloak/start.sh
python3 -m venv ~/.local/share/mai-monitoring/venv
~/.local/share/mai-monitoring/venv/bin/python -m pip install 'httpx>=0.28,<1'
cd monitoring
docker compose -f compose.yaml -f compose.access.yaml up -d alertmanager receiver prometheus grafana access-api
```

В новом realm клиент импортируется из шаблона. Для старого realm после
готовности Keycloak выполните из monitoring команду
`python3 access/keycloak/register.py` с действующим локальным bootstrap-паролем.
Существующий клиент скрипт оставляет без изменений. Назначьте сотруднику
роль viewer, analyst или admin в mai-monitoring. Для локального стенда
issuer должен быть http://localhost:8080/realms/mai-monitoring.

## Проверка

Из monitoring выполните `bash access/login.sh`. Откройте ссылку в браузере,
сверьте код, войдите как сотрудник. Токены остаются в памяти клиента.
Роль проверяет API по подписанному JWT с аудиторией monitoring-api.
После изменения прав обновите сеанс. Выход через 0. Старый скрипт
monitoring.sh с группами Linux остаётся отдельным прототипом.
Viewer получает состояние и алерты, analyst и admin также получают отчёты.
Записи доступа смотрите в логах access-api. Вход в Grafana отдельный.

Дашборды на http://localhost:3000 в папке MAI показывают обзор, состояние
защиты и журнал. Для журнала нужен подключённый Loki. Правила проверяются
в Prometheus на http://localhost:9090/alerts. Пустой журнал возможен до
первого инцидента. Для тестов правил без расходов модели запустите из monitoring
`docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml`
и `docker run --rm --network none -v "$PWD:/etc/prometheus:ro" -w /etc/prometheus --entrypoint /bin/promtool prom/prometheus:latest test rules detectors.test.yml`.

## Расследования

Alertmanager группирует сигналы и передаёт их во внутренний receiver.
SQLite в томе incident_data хранит состояние и результат. Повторная доставка
с тем же fingerprint и startsAt не создаёт второго расследования. События
Loki агрегируются за последние десять минут. При недоступности источника
возвращается null. По умолчанию сохраняются только счётчики (metrics_only).
Для запуска Holmes подготовьте .env.holmes по инструкции README.md. После
проверки разрешённых данных включите автоматические вызовы из monitoring.

```bash
AUTO_INVESTIGATE=1 docker compose -f compose.yaml -f compose.access.yaml --profile ai up -d holmes receiver
```

Внешний API МАИ расходует токены. В запрос включаются тип сигнала и счётчики.
Holmes также может читать метрики и дашборды разрешёнными инструментами.
За пять минут запускается не более одного автоанализа на процесс, остальные
сигналы сохраняются с агрегатами. После перезапуска лимит начинается заново.
Проверяйте state в отчётах. ai_unavailable означает ошибку вызова, interrupted
означает остановку обработчика во время анализа. Автоповтора платного вызова нет.

## Ограничение портов

Для варианта без публикации PostgreSQL и Loki добавьте -f compose.private.yaml
к команде основного проекта после compose.logs.yml. Для снятия публикации
Prometheus и Holmes добавьте -f compose.private.yaml из каталога monitoring к
его команде после compose.access.yaml. Применяйте единый набор файлов при каждом
запуске. При таком режиме используйте Grafana и login.sh, прямые запросы к
9090 и 5050 с хоста недоступны. Нужны отдельная настройка прав Grafana,
защита Docker-хоста и TLS до развёртывания на общем сервере.
