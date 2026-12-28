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
