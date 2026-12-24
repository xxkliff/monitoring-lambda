# Учебный мониторинг

Prometheus: http://localhost:9090. Grafana: http://localhost:3000.
Holmes HTTP API: http://localhost:5050 (это API, не отдельный чат внутри Grafana).

## Первый запуск

Из корня репозитория создайте общую сеть для обоих проектов Compose.
Если сеть уже существует, повторно создавать её не нужно.

```bash
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
cd monitoring
test -f .env.holmes || cp .env.holmes.example .env.holmes
docker compose up -d prometheus grafana
python3 holmes/setup_grafana.py
```

Для сбора метрик агента должен быть запущен backend из корневого Compose.
Имя проекта Compose осталось `monitoring-lab`, чтобы сохранить привязку к томам.

## Holmes: завершение настройки

В папке `monitoring` открой `.env.holmes` и впиши свой ключ после
`MAI_API_KEY=`. `MAI_MODEL=deepseek-v4.1-flash` уже указан. Сохрани существующий
`GRAFANA_API_KEY`: это отдельный ключ служебной учётной записи Viewer.
Файл с ключами исключён из Git. Не публикуй вывод `docker compose config`,
поскольку он может содержать значения переменных.

```bash
nano .env.holmes
docker compose --profile ai up -d --no-deps holmes
docker compose --profile ai ps
docker compose exec holmes python /opt/monitoring/check_connections.py
```

Пересоздание через `up -d` необходимо после изменения `.env.holmes`:
обычный `restart` не обновляет переменные окружения контейнера.

Первый вопрос (использует API модели):

```bash
python3 holmes/ask.py "Ответь по-русски. Найди мои дашборды Grafana, прочитай их панели и проверь доступность Prometheus и изменение его памяти за последние 30 минут. Приведи запросы и фактические результаты. Не придумывай причины, которых не видно в данных."
```

## Что подключено

- `grafana/dashboards`: поиск и чтение дашбордов через служебную учётную запись Viewer.
- `prometheus/metrics`: получение метрик напрямую из Prometheus.
- Модель через `https://api-ai.mai.ru/v1`; ключ передаётся в `x-api-key`.
- Проверка TLS включена; к публичным корневым сертификатам добавлена цепочка из MAI-Agent.
- Максимум 10 шагов расследования, ответ ограничен 4096 токенами.
- Shell, Kubernetes, интернет-поиск и дополнительные интеграции отключены.
- Образ Holmes закреплён по digest.

Входящий API Holmes доступен с компьютера через loopback, без отдельного API-пароля.
Не открывай его наружу в таком виде. Внутри Compose к нему могут обращаться сервисы сети.
Запросы и выбранные данные отправляются внешнему API МАИ при расследовании.
При пустом ключе сервер запускается для проверки интеграций, но вызов модели блокируется.
Денежную стоимость нельзя считать достоверной без настроенных тарифов этой модели.

## Повторное развёртывание

Если `.env.holmes` отсутствует, скопируй `.env.holmes.example` в `.env.holmes`.
Запусти Grafana и Prometheus, затем создай служебный доступ:

```bash
docker compose up -d grafana prometheus
python3 holmes/setup_grafana.py
```

Скрипт запросит пароль администратора Grafana и сохранит токен Viewer в `.env.holmes`,
не печатая его. При уже заполненном токене повторно ничего не создаёт.

Проверка адаптера API без сетевых вызовов:

```bash
docker compose exec holmes python /opt/monitoring/test_mai_auth.py
```

Остановка всех сервисов с сохранением данных:

```bash
docker compose --profile ai down
```

Не добавляй `-v`, если нужно сохранить метрики и дашборды.
Автоматические расследования алертов и вывод ответов Holmes внутри Grafana пока не настроены.

## Поиск инцидентов в Grafana

Перед пересборкой проверь настройки backend в .env, включая ключ модели.
Команды выполняются из корня репозитория.

```bash
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring
docker compose -f docker-compose.yml -f compose.logs.yml up -d --build backend loki alloy
docker compose -f monitoring/compose.yaml up -d prometheus grafana
```

Alloy читает JSON-события контейнера backend и передаёт их в Loki.
Grafana подключается к Loki через общую сеть monitoring.
Открой Grafana → Explore, выбери Loki и выполни запрос за период с тестовым спамом.

```logql
{service="mai-agent-backend"} | json | event="security.spam.detected"
```

Скопируй request_id из события и подставь его вместо REQUEST_ID,
чтобы увидеть связанные события, включая предупреждение при достижении порога.

```logql
{service="mai-agent-backend"} | json | request_id="REQUEST_ID"
```

## Роли сотрудников

[Демонстрация и установка Bash-интерфейса](access/README.md). В каталоге `monitoring`
выполните `bash access/demo.sh`, чтобы проверить роли без изменения пользователей Ubuntu.
