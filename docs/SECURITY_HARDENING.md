# Усиление безопасности контура мониторинга

Документ фиксирует архитектурные меры защиты от компрометации дополнительных LLM
(HolmesGPT и фоновой LLM-модерации) и от компрометации учётных записей администраторов.

## 1. Сетевая изоляция от уязвимого MAI-Agent

* `mai-agent-backend` подключён только к `default` и отдельной сети `mai-scrape`.
* `loki`, `alloy`, `receiver`, `grafana`, `alertmanager` и `holmes` работают вне сетей агента.
  Скомпрометированный агент не может отправлять поддельные логи в Loki или алерты в `receiver`.
* `alloy` не монтирует `/var/run/docker.sock` напрямую — чтение метаданных и логов контейнеров
  идёт через read-only `docker-socket-proxy` (`POST=0`, `EXEC=0`, `SECRETS=0`).
* Webhook `Alertmanager -> receiver (/events)` защищён Bearer-токеном (`receiver_token`) и
  ограничением размера тела запроса (256 КБ).

## 2. Защита HolmesGPT и фоновой LLM-модерации

* **Read-only санитизирующий прокси (`holmes-proxy:8082`)**:
  * HolmesGPT не имеет прямого доступа к Prometheus и Grafana.
  * Для Prometheus разрешены только агрегатные запросы по белому списку префиксов метрик
    (`mai_*`, `llm_tokens_total`, `up`, `container_*`, `node_*`, `process_*`), запрещены
    wildcard-выборки `__name__=~` и чувствительные метки (`email`, `phone`, `token`, `prompt`).
  * Для Grafana разрешены только чтение разрешений и метаданных утверждённых дашбордов
    (`mai-overview`, `mai-security`, `mai-incidents`); запросы к `/api/ds/query`, Loki,
    источникам данных, пользователям и админке блокируются (HTTP 403).
* **DLP-фильтр (`monitoring/gateway/dlp.py`)**:
  * Перед отправкой вопроса аналитика во внешнюю модель блокируются секреты (JWT, API-ключи,
    пароли, приватные ключи) и типовые ПДн (email, телефоны, СНИЛС, паспорт, номера карт).
  * Ответ модели дополнительно очищается от случайно попавших секретов.
* **Неизменяемость дашбордов и источников данных**:
  * `prometheus.yml` и `loki.yml` переведены в `editable: false`, дашборды — `allowUiUpdates: false`.
  * Это исключает SSRF через редактирование datasource и indirect prompt injection через UI Grafana.
* **Контроль бюджета и защита модерации**:
  * Авторасследования в `receiver.py` ограничены `AI_INVESTIGATION_COOLDOWN` и почасовым лимитом
    `AI_MAX_INVESTIGATIONS_PER_HOUR` (по умолчанию 6).
  * В `backend/app/detectors/profanity.py` по умолчанию включён карантин (`MODERATION_AUTO_LEARN=0`):
    найденные моделью слова сохраняются в ограниченный список кандидатов (`custom_words_candidates.txt`),
    не отравляя рабочий словарь; добавлены отдельный ключ `MODERATION_API_KEY`, почасовой бюджет токенов
    и Circuit Breaker (5 ошибок подряд -> пауза 60 с).

## 3. Защита от компрометации админов и суперадминов

* **Разделение ролей (Separation of Duties)**:
  * `viewer` — статус сервисов и активные алерты.
  * `analyst` — дашборды (Viewer), отчёты и чат HolmesGPT.
  * `ops_admin` — операционное управление без прав `Admin` в Grafana.
  * `superadmin` (break-glass) — единственный профиль с правами `Admin` в Grafana и управлением ролями;
    не используется для повседневной работы.
* **Усиление Keycloak и Grafana**:
  * В `mai-monitoring-realm.json` включены Brute Force Protection (5 попыток), парольная политика
    (от 12 символов), короткий TTL access-токена (300 с) и аудит событий входа/администрирования
    (`eventsEnabled`, `adminEventsEnabled`).
  * В Grafana при SSO отключена локальная форма входа (`GF_AUTH_DISABLE_LOGIN_FORM=true`), а после
    первичного бутстрапа `setup_grafana.py` рекомендуется задать `GF_AUTH_BASIC_ENABLED=false`.
  * В `access-api` поддержан мгновенный отзыв токенов через изолированный том `revocation_data`
    (`/revocations/revoked_subjects.json`, недоступный для `receiver`) и закрыт аудит для `DELETE /chat/{cid}`.
  * Контейнеры `holmes-proxy`, `receiver`, `access-api` и `cadvisor` запускаются с `cap_drop: [ALL]`
    и `no-new-privileges:true`; у `cadvisor` убраны монтирования `/:/rootfs:ro` и `/var/lib/docker:ro`.
  * Прокси `holmes-proxy` требует `holmes_proxy_token` на всех маршрутах (`/prometheus/*`, `/grafana/*`, `/loki/*`),
    ограничивает `query_range` (<= 24 ч, `step >= 15s`), фильтрует поля `/api/v1/alerts`, а `chat.py` проверяет
    склейку последних реплик в DLP.
  * События Keycloak (`mai-keycloak`) и `access-api` (`mai-access-api`) доставляются через Alloy в Loki.
