# Нагрузочные и отказоустойчивые испытания MAI-Agent

## 1. Запуск Mock LLM Server (без расходов на API модели)

```bash
python3 scripts/loadtest/mock_llm.py --host 0.0.0.0 --port 8099 --latency-ms 150 --jitter-ms 50
```

Для проверки алертов `MaiLLMErrorRate` / `MaiLLMUnavailable` добавьте инъекцию ошибок:

```bash
python3 scripts/loadtest/mock_llm.py --host 0.0.0.0 --port 8099 --error-rate 0.25 --error-status 503
```

Укажите в `.env` для тестового прогона:
`LLM_BASE_URL=http://host.docker.internal:8099/v1` и `HERMES_BASE_URL=http://host.docker.internal:8099/v1`.

## 2. Матрица нагрузочных сценариев (Locust)

| Сценарий | Пользователи (`-u`) | Скорость спавна (`-r`) | Ожидаемый поток |
|---|---:|---:|---:|
| Обычный | 50 | 5 | ~2 msg/s |
| Повышенный | 200 | 20 | ~10 msg/s |
| Пиковый | 500 | 50 | ~25 msg/s |
| Стресс-тест | 1000 | 100 | ~50 msg/s |
| Экстремальный | 2000 | 200 | ~100 msg/s |

Пример запуска:

```bash
locust -f scripts/loadtest/locustfile.py --headless --host http://127.0.0.1:8000 -u 200 -r 20 -t 5m
```

## 3. Проверка независимости агента от отказов мониторинга (Chaos-чеклист)

Во время прогона на профиле 50 пользователей последовательно остановите и восстановите:

```bash
docker compose -f monitoring/compose.yaml stop prometheus grafana alertmanager holmes holmes-proxy receiver
docker compose -f docker-compose.yml -f compose.logs.yml stop alloy loki
```

Критерий приёмки: `GET /ready` возвращает `200`, `POST /chat/sessions/{id}/messages` продолжает
обрабатываться без роста 5xx-ошибок и без утечки памяти контейнера `backend`.

## 4. Изолированный тест очереди веб-чата

Из корня проекта в WSL при наличии локальных образов pgvector/pgvector:pg16 и redis:7-alpine выполните

```bash
docker compose build backend
bash scripts/loadtest/isolated.sh
```

Сценарий проверяет образ mai-agent-backend:latest. Он создаёт внутреннюю сеть Docker, отдельные PostgreSQL и Redis, API и клиент. У API 2 CPU, 1 ГиБ и один процесс. Внешних ключей нет. Вместо Hermes используется ответ через 1 с, вместо модельной классификации — no_match. Вход по HTTP напрямую в backend. Внешняя модель, процессы Hermes, TLS, Telegram и мониторинг в замер не входят.

Контрольный прогон на базе d4d533e после освобождения соединения до ожидания модели. Созданы 500 сессий за 12,49 с. Каждая ступень подачи сообщений длится 10 с, затем клиент ждёт завершения запросов. Пауза перед восстановлением 3 с. Перцентили рассчитаны только по успешным ответам.

| Подача | HTTP 200 | HTTP 503 | p95, мс | p99, мс |
|---|---:|---:|---:|---:|
| 10/с | 100 | 0 | 1025 | 1028 |
| 25/с | 224 | 26 | 4994 | 4999 |
| 50/с | 224 | 276 | 5022 | 5026 |
| 100 одновременно | 96 | 4 | 6280 | 6349 |
| 5/с после пика | 20 | 0 | 1023 | 1029 |

До исправления при 25/с наблюдались 40 соединений idle in transaction, 48 успешных ответов, один HTTP 500 и 201 таймаут чтения. После исправления нет HTTP 500 и таймаутов, но целевые 25/с без отказов не достигнуты. Для оценки устойчивой производительности нужен длительный прогон с реальным временем работы Hermes.

### Прогон после оптимизации очереди (`LLM_MAX_CONCURRENCY=32`, `LLM_MAX_QUEUE=128`, `LLM_QUEUE_TIMEOUT_SECONDS=30`)

Те же условия (1 процесс `backend`, 2 CPU, 1 GiB, PostgreSQL + Redis, 500 сессий за 12,48 с, 501 ключ в Redis, 0 ошибок в логах API):

| Подача | HTTP 200 | HTTP 503 | p50, мс | p95, мс | p99, мс |
|---|---:|---:|---:|---:|---:|
| 10/с | 100 | 0 | 1005 | 1006 | 1008 |
| 25/с | 250 | 0 | 1005 | 1007 | 1012 |
| 50/с | 500 | 0 | 3536 | 7188 | 8113 |
| 100 одновременно | 100 | 0 | 2284 | 3461 | 4041 |
| 5/с после пика | 20 | 0 | 1006 | 1006 | 1009 |

## 5. Дополнительные стендовые сценарии

* **Реальный Hermes + Mock LLM** (без расходов на внешний API):
  ```bash
  python3 scripts/loadtest/hermes_mock_bench.py --base-url http://127.0.0.1:8000 --sessions 4 --turns 3
  ```
* **Автоматический Chaos-тест** (отказ мониторинга, PostgreSQL с автовосстановлением, Redis):
  ```bash
  python3 scripts/loadtest/chaos_suite.py --target all
  ```
  Контрольный результат: `monitoring (8 stopped) -> 100/100 200 OK`, `postgres -> 503 during outage, recovered_200=True`.
* **Длительный Soak-тест на утечки памяти**:
  ```bash
  python3 scripts/loadtest/soak_test.py --duration 60 --workers 25 --interval 15 --max-growth-mb 64
  ```
  Контрольный результат (60 с, 4 100 запросов, 0 ошибок 5xx): `167.2 -> 169.5 MiB` (`+2.3 MiB`, плато).
* **Проверка развёртывания на чистом сервере**:
  ```bash
  bash scripts/verify_clean_deploy.sh
  ```
