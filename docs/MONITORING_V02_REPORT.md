# Техническое дополнение к отчёту — версия 0.2.0

Документ фиксирует результаты развития системы мониторинга MAI-Agent после релиза 0.1.0 (MVP):
усиление безопасности дополнительных LLM и контура администрирования, контроль ресурсов и памяти,
готовность к горизонтальному масштабированию, CI-конвейер и результаты живых испытаний на стенде.

## 1. Архитектурное усиление безопасности

### 1.1 Изоляция контура мониторинга от уязвимого MAI-Agent
* Сети разделены на `mai-scrape` (только `backend` ↔ `prometheus`) и внутреннюю `monitoring`
  (`loki`, `alloy`, `receiver`, `grafana`). Из контейнера `backend` проверена недоступность
  `loki:3100`, `receiver:8081`, `grafana:3000` и `holmes-proxy:8082`.
* Прямое монтирование `/var/run/docker.sock` убрано из `alloy` и заменено на read-only
  `docker-socket-proxy` во внутренней сети (`POST=0`, `EXEC=0`, `SECRETS=0`).
* Webhook `Alertmanager → receiver (/events)` защищён Bearer-токеном (`/run/secrets/receiver_token`)
  и ограничением размера тела запроса (256 КБ).
* Добавлен опциональный HTTPS edge-прокси (`compose.tls.yaml`, `monitoring/tls/nginx.conf`) с TLS 1.2/1.3,
  HSTS, явным `404` на `/metrics` и `/mcp`, и IP rate-limit для `/chat/sessions` (`10r/m`) и `/chat/*` (`30r/m`).

### 1.2 Защита дополнительных LLM (HolmesGPT и фоновая модерация)
* **Read-only санитизирующий прокси (`monitoring/gateway/holmes_proxy.py`, порт `8082`)**:
  * HolmesGPT обращается к Prometheus и Grafana исключительно через прокси.
  * Для Prometheus действует белый список префиксов агрегатных метрик (`mai_*`, `llm_tokens_total`,
    `up`, `container_*`, `node_*`, `process_*`, `prometheus_*`); wildcard-выборки (`__name__=~`) и
    чувствительные метки (`email`, `phone`, `token`, `prompt`, `secret`) отклоняются с HTTP 403.
  * Для Grafana разрешены только чтение прав и метаданных утверждённых дашбордов (`mai-overview`,
    `mai-security`, `mai-incidents`); запросы к `/api/ds/query`, Loki, источникам данных, пользователям
    и админке блокируются с HTTP 403 (подтверждено на живом стенде).
* **DLP-фильтр (`monitoring/gateway/dlp.py`)**: перед отправкой вопроса аналитика во внешнюю модель
  блокируются секреты (JWT, API-ключи, пароли, приватные ключи) и типовые ПДн (email, телефоны, СНИЛС,
  паспорт, номера карт), а ответ очищается от случайно попавших секретов.
* **Неизменяемость Grafana**: `prometheus.yml` и `loki.yml` переведены в `editable: false`, дашборды —
  в `allowUiUpdates: false` (защита от SSRF через редактирование datasource и indirect prompt injection через UI).
* **Фоновая LLM-модерация (`backend/app/detectors/profanity.py`)**: по умолчанию включён режим карантина
  (`MODERATION_AUTO_LEARN=0` → `custom_words_candidates.txt` с лимитом 500 слов), ограничение рабочего
  словаря (2000 слов), поддержка отдельного ключа `MODERATION_API_KEY`, почасовой лимит токенов и
  Circuit Breaker (5 последовательных ошибок → пауза 60 с).
* **Раздельный учёт стоимости ИИ**: добавлены `mai_llm_tokens_by_source_total{source="hermes"|"moderation"}`,
  метрики HolmesGPT (`mai_holmes_requests_total`, `mai_holmes_dlp_blocked_total`, `mai_holmes_request_duration_seconds`)
  и почасовой лимит авторасследований `AI_MAX_INVESTIGATIONS_PER_HOUR=6`.

### 1.3 Защита от компрометации админов и суперадминов
* В `mai-monitoring-realm.json` введено разделение ролей (`viewer`, `analyst`, `ops_admin`, `superadmin`),
  включены Brute Force Protection (5 попыток), парольная политика (от 12 символов), короткий TTL access-токена
  (300 с) и аудит событий входа и администрирования (`eventsEnabled`, `adminEventsEnabled`).
* В Grafana права `Admin` выдаются только роли `superadmin`; отключена локальная форма входа при SSO
  (`GF_AUTH_DISABLE_LOGIN_FORM=true`).
* В `access-api` закрыт пробел аудита для `DELETE /chat/{cid}`, добавлены метрики отказов доступа
  (`mai_access_requests_total`) и мгновенный отзыв JWT через `monitoring/access/revoke.py` + `REVOKED_SUBJECTS_FILE`.
* Alloy собирает события `mai-keycloak` и `mai-access-api` в Loki; добавлены алерты `MaiAccessDeniedSpike`
  и `MaiHolmesDLPBlocked`.

## 2. Ограничение ресурсов, отказоустойчивость и масштабирование

* Ограничена память `SessionBudgets` (`max_sessions=10000`, LRU-вытеснение) и SQLite `events.db`
  (автоочистка по `INCIDENT_RETENTION_DAYS=30` и `INCIDENT_MAX_ROWS=10000`).
* Введён ограничитель конкурентности и очереди к LLM (`backend/app/concurrency.py`: `LLM_MAX_CONCURRENCY`,
  `LLM_MAX_QUEUE`, `LLM_QUEUE_TIMEOUT_SECONDS`, метрики `mai_llm_active_turns`, `mai_llm_queue_depth`,
  `mai_llm_queue_rejected_total`) с контролируемым HTTP 503 + `Retry-After`.
* Настроен пул соединений PostgreSQL (`db_pool_size=20`, `db_max_overflow=20`, `db_pool_timeout=10`, `db_pool_recycle=1800`).
* Подключены контейнерные метрики `cAdvisor`, политики хранения Prometheus (`14d` / `2GB`) и Loki (`336h`),
  4 новые панели на `mai-overview.json` и 20 протестированных правил оповещения Prometheus.
* Реализован опциональный адаптер общего состояния в Redis (`backend/app/state_store.py`) с прозрачным
  откатом в локальную память при сбое Redis и оверлей горизонтального масштабирования (`compose.ha.yaml` + Nginx LB).
* Добавлены скрипты бэкапа и проверки восстановления (`scripts/backup/backup.sh`, `restore.sh`) и
  эксплуатационный `docs/RUNBOOK.md`.
* Настроен CI-конвейер GitHub Actions (`.github/workflows/ci.yml`): Python-тесты, 4 набора `promtool`,
  `amtool`, сборка фронтенда, `docker compose config` и скан секретов `gitleaks`.

## 3. Результаты испытаний (версия 0.2.0)

### 3.1 Автоматизированные тесты

| Набор проверок | Результат |
|---|---|
| Backend (`tests/`, включая `test_p0`, `test_profanity_hardening`, `test_resilience_bounds`, `test_concurrency_and_cost`, `test_redis_state`) | **202 из 202** |
| Шлюз, Holmes-прокси, DLP и RBAC (`monitoring/gateway/`) | **14 из 14** (+1 опциональный live-тест) |
| Генератор алертов (`monitoring/alerts/test_configure.py`) | **7 из 7** |
| Консоль и отзыв JWT (`monitoring/access/client/`, `test_revoke.py`) | **14 из 14** |
| Mock LLM Server (`scripts/loadtest/test_mock_llm.py`) | **2 из 2** |
| Prometheus `promtool check rules` и `test rules` (4 набора, 20 правил) | **PASS** |
| Alertmanager `amtool check-config`, сборка `frontend`, `gitleaks` | **PASS** |

### 3.2 Живые испытания на Docker-стенде

| Испытание | Методика | Фактический результат |
|---|---|---|
| Изоляция сети и политика `holmes-proxy` | Прямые TCP/HTTP-пробы из `backend` и `holmes-proxy` | `loki`/`receiver`/`grafana`/`holmes-proxy` недоступны из `backend`; `holmes-proxy` вернул `403` на Loki-прокси и wildcard PromQL, `200` на `up` |
| Нагрузочный профиль HTTP (1 инстанс `backend`) | 25 потоков × 250 запросов и 50 потоков × 500 запросов (`/ready`, `/chat/sessions/{id}`) | **119.8 req/s** (`p50=180.4 ms`, `p95=455.3 ms`, `p99=497.2 ms`, 0 ошибок) и **119.5 req/s** (`p50=357.6 ms`, `p95=754.6 ms`, `p99=833.6 ms`, 0 ошибок) |
| Холодный старт сессии Hermes | `POST /chat/sessions` (спавн `hermes-acp`) | `201 Created` за **16.8 с**, прирост памяти контейнера **~83–110 MiB** на один живой процесс |
| Chaos-испытание (отказ всего мониторинга) | Одновременная остановка 8 контейнеров (`prometheus`, `grafana`, `alertmanager`, `receiver`, `holmes-proxy`, `cadvisor`, `alloy`, `loki`) и 100 параллельных запросов к `backend` | **100 из 100** ответов `200 OK` за `1.34 s` (**0 ошибок 5xx**); стек мониторинга восстановился штатно после запуска |
| Потребление памяти под нагрузкой | `docker stats --no-stream` | `backend`: `476–671 MiB`, `postgres`: `86–120 MiB`, `loki`: `40–63 MiB`, `alloy`: `41–43 MiB`, `prometheus`: `42–67 MiB`, `grafana`: `254–269 MiB` |
| Резервное копирование БД | `pg_dump -Fc` + `pg_restore --list` по 3 БД и `PRAGMA integrity_check` по SQLite | `mai_backend` (`5947 B`, 28 записей), `mai_agent` (`13677 B`, 51 запись), `mai_fis_gia` (`4238 B`, 22 записи), `events.db`: `ok` |

## 4. Экспериментально выявленные пределы и рекомендации для пилота

1. **Главное узкое место под пиковой нагрузкой** — не HTTP-слой и не детекторы (1 экземпляр `backend`
   держит ~120 HTTP req/s без ошибок), а **холодный запуск процесса `hermes-acp`** (~16.8 с и ~85–110 MiB
   RAM на сессию). При 500–2000 одновременных абитуриентах в пике приёмной кампании необходимо
   горизонтальное масштабирование (`compose.ha.yaml` с Redis и балансировщиком) и ограничение скорости
   создания новых сессий на edge-прокси (`compose.tls.yaml`).
2. Для полного сквозного прогона на 500–2000 виртуальных пользователей без расходов на API предусмотрен
   `scripts/loadtest/mock_llm.py` + `scripts/loadtest/locustfile.py`.
3. Перед переводом в промышленную эксплуатацию в институте требуется заменить локальные сертификаты
   на доверенные TLS-сертификаты, перевести Keycloak из `start-dev` в production-режим с внешним
   хранилищем, включить обязательную 2FA (TOTP) для `ops_admin`/`superadmin` и подключить внешний
   маршрут уведомлений дежурных в Alertmanager.

## 5. Дополнение v0.2.2 — оптимизация очереди, session-affinity HA, Chaos и Soak-испытания

Поверх ветки `fix/release-0.2.1` (освобождение соединений PostgreSQL до ожидания Hermes, текстовый режим чата,
корреляция Loki через `holmes-proxy` и распределённое состояние Redis) выполнены следующие доработки и замеры:

1. **Оптимизация очереди LLM (`backend/app/concurrency.py`)**:
   * Повышены значения по умолчанию до `LLM_MAX_CONCURRENCY=32`, `LLM_MAX_QUEUE=128`, `LLM_QUEUE_TIMEOUT_SECONDS=30`
     и добавлена гистограмма времени ожидания слота `mai_llm_queue_wait_seconds`.
   * На изолированном стенде `scripts/loadtest/isolated.py` (2 CPU, 1 GiB, 1 процесс `backend`, PostgreSQL + Redis, 1 с на ответ):
     * `25/с`: успешность выросла с **89,6% (`224/250`, p95 4994 мс)** до **100% (`250/250`, p95 1007 мс)**;
     * `50/с`: успешность выросла с **44,8% (`224/500`)** до **100% (`500/500`, p95 7188 мс)**;
     * `100 одновременно`: успешность выросла с **96% (`96/100`, p95 6280 мс)** до **100% (`100/100`, p95 3461 мс)**;
     * `0` ошибок в логах API, `501` ключ в Redis.
2. **Горизонтальное масштабирование с сохранением сессий Hermes (`monitoring/ha/nginx-lb.conf`)**:
   * Переход с `least_conn` на `hash $session_affinity_key consistent` (извлечение UUID из `/chat/sessions/<uuid>`,
     для создания новых сессий — `$request_id`). Повторные сообщения одной сессии попадают на ту же тёплую
     реплику с уже запущенным процессом `hermes-acp`.
3. **Отказоустойчивость (`scripts/loadtest/chaos_suite.py`) и Soak-тест (`scripts/loadtest/soak_test.py`)**:
   * Остановка всех 8 контейнеров мониторинга: **100/100 `200 OK`**.
   * Остановка PostgreSQL: `/ready` корректно отдаёт `503` и автоматически возвращается к `200` после запуска БД.
   * 60-секундный soak-прогон (25 потоков, **4 100 запросов**, `0` ошибок 5xx): память `backend` вышла на плато
     `167.2 → 169.5 MiB` (`+2.3 MiB`), утечек памяти не обнаружено.
4. **Проверка развёртывания на чистом сервере**: добавлен автоматизированный скрипт `scripts/verify_clean_deploy.sh`
   и сценарий нагрузочного прогона с настоящим Hermes + Mock LLM (`scripts/loadtest/hermes_mock_bench.py`).
