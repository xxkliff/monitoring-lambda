# Локальный MVP для лаборатории

Используйте только синтетические данные. Режим Keycloak start-dev, HTTP и
локальные Docker-сети предназначены для однопользовательского стенда.
Команды выполняются из корня MAI-Agent в Ubuntu. Требуется Docker Compose
2.24.4 или новее, Python 3 с venv и OpenSSL.

## Повторный запуск

Из корня подготовленного проекта выполните `bash monitoring/start-mvp.sh`,
затем `bash monitoring/access/login.sh`. Если стенд работает, достаточно второй команды.
Ключи читаются из ~/.config/mai-monitoring/secrets. Скрипт не извлекает их
из работающих контейнеров. Не удаляйте тома с данными. Прямые команды
Compose без private-файлов могут снова открыть порты.

## Чат с HolmesGPT

В меню analyst или admin выберите 5. Попробуйте «Открой в Grafana mai-security,
назови первую панель и её PromQL». Затем спросите «Что показывает этот запрос?».
Enter отправляет вопрос, стрелки прокручивают историю, Ctrl+L начинает новый диалог,
Esc возвращает в меню и запрашивает удаление контекста. Во время ответа клиент ждёт
до 325 секунд. Ctrl+C завершает консоль и не гарантирует отмену уже оплаченного вызова.

Access API проверяет подпись JWT и роль. Один сотрудник может отправить до 5 вопросов
в минуту, один одновременно. Лимит вопроса 1500 знаков. Модель получает до 4 последних
пар реплик, по 3000 знаков на предыдущий ответ. Через 15 минут простоя контекст
недоступен и очищается при следующем запросе. Ограничения действуют в одном процессе.
В Loki запрос `{service="mai-access-api"} | json` показывает аудит без текста вопросов.
Внешний API МАИ получает запрос и выбранные моделью данные. Используйте синтетические данные.

## Чистая установка

Подготовьте .env по .env.example и задайте уникальный длинный URL-безопасный POSTGRES_PASSWORD.
Пример ниже использует один ключ API МАИ для обеих моделей.
Не перезаписывайте существующие настройки. Сборка backend создаёт локальный
образ mai-agent-backend:latest для сервисов мониторинга. Если имя проекта
переопределено, укажите для этих сервисов фактическое имя образа.

```bash
read -rsp 'API МАИ: ' LLM_API_KEY; echo
export LLM_API_KEY MAI_API_KEY="$LLM_API_KEY"
python3 monitoring/runtime.py --bootstrap
unset LLM_API_KEY MAI_API_KEY
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml up -d --build
bash monitoring/access/keycloak/start.sh
# После готовности Keycloak
python3 monitoring/access/keycloak/grafana.py
python3 -m venv ~/.local/share/mai-monitoring/venv
~/.local/share/mai-monitoring/venv/bin/python -m pip install 'httpx>=0.28,<1'
cd monitoring
docker compose -f compose.yaml -f compose.access.yaml -f compose.private.yaml up -d --wait alertmanager receiver prometheus grafana access-api
# Введите пароль администратора Grafana. Только для нового тома он хранится
# в ~/.config/mai-monitoring/secrets/grafana_bootstrap
python3 holmes/setup_grafana.py
cd ..
bash monitoring/start-mvp.sh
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
Записи доступа смотрите в логах access-api. Пункт 3 открывает Grafana в системном браузере через Keycloak SSO. Для входа нужен email в профиле. Роли analyst и viewer получают Viewer, admin получает Admin организации. Секрет клиента хранится вне репозитория в ~/.config/mai-monitoring/secrets/grafana_oidc. После входа выход через 0, Esc или Ctrl+C завершает сеанс Keycloak и открывает http://localhost:3000/logout в системном браузере. Это закрывает текущую сессию Grafana в этом профиле, даже если там открыт другой аккаунт. Для других профилей или устройств выполните выход отдельно. При аварийном завершении процесса выход не гарантирован.

Дашборды на http://localhost:3000 в папке MAI показывают обзор, состояние
защиты и журнал. Для журнала нужен подключённый Loki. Активные алерты доступны в пункте 2. Пустой журнал возможен до
первого инцидента. Для тестов правил без расходов модели запустите из monitoring
`docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml`
и `docker run --rm --network none -v "$PWD:/etc/prometheus:ro" -w /etc/prometheus --entrypoint /bin/promtool prom/prometheus:latest test rules detectors.test.yml alerts.test.yml`.

## Расследования

Alertmanager группирует сигналы и передаёт их во внутренний receiver.
SQLite в томе incident_data хранит состояние и результат. Повторная доставка
с тем же fingerprint и startsAt не создаёт второго расследования. События
Loki агрегируются за последние десять минут. При недоступности источника
возвращается null. По умолчанию сохраняются только счётчики (metrics_only).
После
проверки разрешённых данных включите автоматические вызовы из monitoring.

```bash
AUTO_INVESTIGATE=1 bash start-mvp.sh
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

## Настройка алертов P1.1

Из корня проекта в Ubuntu выполните следующие команды. Первая проверка создаст
monitoring/.env.alerts из .env.alerts.example, если файла ещё нет.

```bash
python3 monitoring/alerts/configure.py
nano monitoring/.env.alerts
python3 monitoring/alerts/configure.py --apply
```

Без флага выполняется только проверка. При обычном запуске start-mvp.sh настройки
применяются автоматически. Прямой запуск Compose без генератора использует базовые
YAML и может сбросить изменения. При применении возможен короткий перерыв в сборе
метрик при пересоздании контейнеров. Тома сохраняются.

PROFILE задаёт начальные значения. Раскомментируйте отдельные строки, чтобы
переопределить их. Порядок строк не важен. Повторы и неизвестные ключи запрещены.

| Профиль | RPS | Выдержка | Минимум запросов для ошибок | Ограничения чата | Завершения сессий | Ожидание группы |
|---|---:|---|---:|---:|---:|---|
| production | 20 | 2m | 100 | 1 | 1 | 10s |
| development | 2 | 30s | 10 | 1 | 1 | 5s |
| admission | 60 | 2m | 200 | 10 | 5 | 10s |

production воспроизводит исходные семь правил. Два других профиля демонстрационные.
Окна задаются одним целым числом с единицей s, m или h, от 90s до 24h.
ERROR_RATE_THRESHOLD — доля ошибок (0.05 означает 5%). Пороги событий задают
минимальное число срабатываний в окне. Они не меняют лимиты детекторов Python.
TOKEN_BUDGET_THRESHOLD считает превышения бюджета, а не расход токенов.
AUTO_INVESTIGATE=1 включает платный анализ, одноимённая переменная оболочки
имеет приоритет. AI_INVESTIGATION_COOLDOWN задаётся в секундах, минимум 60.
Не храните в этом файле пароли или ключи.

Генератор проверяет значения, затем запускает promtool и amtool. При ошибке
проверки активные контейнеры не меняются. Версии находятся в alerts/generated.
После успешного запуска записывается active.json. При сбое развёртывания
генератор пытается восстановить предыдущую успешную версию трёх сервисов.
Исправьте локальный .env.alerts перед повторным запуском.

Проверки из каталога monitoring — `python3 -m unittest discover -s alerts -v`
и оба набора promtool из раздела проверки. На стенде проверена смена порога
20 → 21 RPS, отказ при отрицательном значении и восстановление 20 RPS.
