<h1 align="center">MAI-Agent Monitoring</h1>

<p align="center">
  <b>Система мониторинга, защиты и расследования инцидентов для ИИ-агента приёмной комиссии МАИ</b><br>
  Лаборатория искусственного интеллекта Lambda · Версия 0.2.3
</p>

<p align="center">
  <a href="#о-проекте">О проекте</a> ·
  <a href="#архитектура">Архитектура</a> ·
  <a href="#безопасность">Безопасность</a> ·
  <a href="#установка-и-деплой">Установка и деплой</a> ·
  <a href="#руководство-сисадмина">Сисадмину (Keycloak и роли)</a> ·
  <a href="#терминальный-вход-и-чат-с-holmesgpt">Чат с HolmesGPT</a> ·
  <a href="#алерты-и-нагрузка">Алерты и нагрузка</a> ·
  <a href="#проверки-и-ci">Проверки и CI</a>
</p>

## О проекте

**MAI-Agent** — цифровой сотрудник приёмной комиссии МАИ (веб-чат и Telegram-бот на базе **Hermes Agent**), который консультирует абитуриентов по поступлению. Агент работает в **sessionless**-архитектуре без аккаунтов абитуриентов и в лабораторном контуре используется для отработки атак и механизмов защиты.

Данный репозиторий объединяет сам агент и полноценный **контур мониторинга и информационной безопасности**:
- **мгновенная защита в приложении** — антиспам, жёсткий rate-limit, двухступенчатая модерация лексики (словарь + фоновая LLM в режиме карантина), бюджеты токенов, детекция и остановка зацикливания инструментов Hermes, ограничитель очереди к LLM;
- **наблюдаемость** — метрики Prometheus (приложение, LLM, детекторы, очереди, `cAdvisor`), структурированные JSON-логи без ПДн и текстов сообщений (`Alloy` → `Loki`), 3 неизменяемых дашборда Grafana и 20 протестированных правил оповещения;
- **расследования и контроль доступа** — Keycloak SSO и RBAC (`viewer`, `analyst`, `ops_admin`, `superadmin`), терминальная консоль с чатом ИИ-аналитика **HolmesGPT** через read-only санитизирующий прокси (`holmes-proxy`) и DLP-фильтр;
- **отказоустойчивость и масштабирование** — независимость агента от падения мониторинга и Redis, опциональный HA-оверлей (`compose.ha.yaml` с Redis и Nginx session-affinity), HTTPS edge-прокси (`compose.tls.yaml`), бэкапы и GitHub Actions CI.

## Архитектура

Система разделена на четыре изолированных контура:

```mermaid
flowchart LR
    User["Абитуриент (Web / Telegram)"] --> Edge["Edge Nginx (TLS 1.2/1.3, IP rate-limit)"]
    Edge --> LB["Nginx LB (consistent hash по session UUID)"]
    LB --> Backend["MAI-Agent Backend (FastAPI + детекторы + очередь 32/128)"]
    Backend --> PG["PostgreSQL (mai_backend, mai_agent, mai_fis_gia)"]
    Backend -. опционально .-> Redis["Redis (общие окна + fallback в память)"]
    Backend --> Hermes["Hermes Agent (hermes-acp, restricted_acp)"]

    subgraph Scrape["Сеть mai-scrape"]
        Backend -- "/metrics (Bearer metrics_token)" --> Prom["Prometheus (20 правил, 14d/2GB)"]
    end

    subgraph Logs["Контур логов"]
        SockProxy["docker-socket-proxy (read-only, POST=0)"] --> Alloy["Grafana Alloy"]
        Alloy --> Loki["Loki (retention 14d)"]
    end

    subgraph Monitoring["Контур мониторинга и доступа"]
        Cadvisor["cAdvisor (/sys:ro, cap_drop ALL)"] --> Prom
        Prom --> AM["Alertmanager"]
        AM -- "Bearer receiver_token, <=256KB" --> Recv["Receiver (SQLite events.db)"]
        Prom --> Graf["Grafana (immutable UI)"]
        Loki --> Graf
        KC["Keycloak (OIDC, RBAC, Audit)"] --> API["Access API + DLP + Revocation Store"]
        KC --> Graf
        API --> Holmes["HolmesGPT (сеть assistant)"]
        Holmes -- "Bearer holmes_proxy_token" --> HProxy["holmes-proxy:8082"]
        HProxy --> Prom
        HProxy --> Graf
    end
```

### Основные компоненты

| Компонент | Технологии | Назначение |
|---|---|---|
| **MAI-Agent Backend** | Python 3.12, FastAPI, SQLAlchemy, Alembic | Транспорт Web/Telegram ↔ Hermes (ACP stdio), встроенный MCP (`/mcp`), детекторы, очередь LLM, `/metrics`, JSON-события |
| **Hermes Agent** | `hermes-agent==0.19.0`, `acp==0.9.0` | Ядро диалога (`deepseek-v4.1-flash` через `api-ai.mai.ru/v1`), память `MEMORY.md`, история `state.db`, обёртка `restricted_acp.py` |
| **Frontend** | React, TypeScript, Vite, Nginx | Веб-чат без регистрации (текстовый режим), хранение UUID сессий в `localStorage` |
| **PostgreSQL** | `pgvector/pgvector:pg16` | 3 независимые БД: `mai_backend` (служебная), `mai_agent` (база знаний, read-only MCP), `mai_fis_gia` (синтетическая ФИС ГИА) |
| **Prometheus + Alertmanager** | `prom/prometheus`, `alertmanager:v0.28.1` | Сбор метрик раз в 30 с, 20 правил оповещения, профильная конфигурация (`configure.py`), хранение 14 дней / 2 ГБ |
| **Alloy + Loki** | `grafana/alloy:v1.22.0`, `grafana/loki:3.7.11` | Сбор JSON-логов `backend`, `access-api` и `keycloak` через read-only `docker-socket-proxy`, хранение 14 дней |
| **Grafana** | `grafana/grafana` | 3 неизменяемых дашборда в папке `MAI` (`mai-overview`, `mai-security`, `mai-incidents`), SSO через Keycloak |
| **HolmesGPT + `holmes-proxy`** | HolmesGPT, FastAPI | ИИ-аналитик с доступом только к обобщённым агрегатам Prometheus, 3 дашбордам Grafana и проекции событий Loki |
| **Keycloak + Access API** | Keycloak `26.8.4`, FastAPI, PyJWT | Аутентификация сотрудников, RBAC, мгновенный отзыв токенов, DLP-фильтр чата, аудит доступа |

## Безопасность

Подробная модель угроз и принятые меры описаны в [docs/SECURITY_HARDENING.md](docs/SECURITY_HARDENING.md). Ключевые механизмы:

- **Сетевая изоляция уязвимого агента:** `backend` подключён только к `default` и `mai-scrape`. У него нет сетевого маршрута к `loki`, `receiver`, `grafana` и `holmes-proxy` — скомпрометированный агент не может подделывать логи и алерты.
- **Ограничение Docker-сокета:** `alloy` не монтирует `/var/run/docker.sock` напрямую — чтение идёт через read-only `docker-socket-proxy` (`POST=0`, `EXEC=0`, `SECRETS=0`, `CONTAINERS=1`, `NETWORKS=1`).
- **Защита HolmesGPT (только обобщённые данные):**
  - все запросы к Prometheus, Grafana и Loki идут через `holmes-proxy:8082` с обязательным Bearer-токеном `holmes_proxy_token`;
  - в Prometheus разрешены только агрегатные префиксы (`mai_*`, `llm_tokens_total`, `up`, `container_*`, `node_*`, `process_*`), запрещены wildcard `__name__=~`, чувствительные метки и тяжёлые `query_range` (> 24 ч или `step < 15s`);
  - в Grafana открыты только права и метаданные 3 дашбордов (`mai-overview`, `mai-security`, `mai-incidents`); запросы к `/api/ds/query`, сырому Loki, пользователям и админке блокируются (`403`);
  - в `access-api` работает DLP-фильтр (`monitoring/gateway/dlp.py`), блокирующий секреты (JWT, API-ключи, пароли) и ПДн (email, телефоны, СНИЛС, паспорт, карты) как в одном сообщении, так и при разбиении по соседним репликам диалога.
- **Защита от компрометации админов:**
  - разделение ролей `viewer`, `analyst`, `ops_admin`, `superadmin` (только `superadmin` получает `Admin` в Grafana);
  - дашборды и источники данных Grafana неизменяемы из UI (`editable: false`, `allowUiUpdates: false`), форма локального входа отключена;
  - в Keycloak включены Brute Force Protection (5 попыток), парольная политика (от 12 символов), TTL access-токена 300 с и аудит событий входа/администрирования в Loki;
  - список отозванных токенов (`revoked_subjects.json`) вынесен в отдельный том `revocation_data` (`:ro` только в `access-api`, недоступен для `receiver`);
  - контейнеры `holmes-proxy`, `receiver`, `access-api`, `cadvisor` работают с `cap_drop: [ALL]` и `no-new-privileges:true`.
- **Защита детекторов приложения:**
  - `restricted_acp.py` оставляет агенту только `read_admissions` (и синтетические ФИС-инструменты при `MAI_SYNTHETIC_DEMO=1`);
  - фоновая LLM-модерация (`profanity.py`) по умолчанию работает в режиме карантина (`MODERATION_AUTO_LEARN=0` → `custom_words_candidates.txt`), имеет отдельный ключ, почасовой бюджет токенов и Circuit Breaker;
  - память `SpamDetector`, `ActiveSessionTracker`, `SessionBudgets` и SQLite `events.db` жёстко ограничена.

## Установка и деплой

Требования: **Ubuntu / WSL2** (или Linux-сервер), **Docker Engine + Docker Compose v2.24.4+**, **Python 3.11+** (`venv`), **OpenSSL**.

### 1. Подготовка `.env` и локальных секретов

Секреты хранятся вне репозитория в `~/.config/mai-monitoring/secrets` (права `0700`). Никогда не коммитьте `.env` и не публикуйте вывод `docker compose config`.

```bash
git clone https://github.com/xxkliff/monitoring-lambda.git
cd monitoring-lambda

# 1. Настроить .env (задайте длинный URL-безопасный POSTGRES_PASSWORD и AI_API_CA_BUNDLE)
cp .env.example .env
# В .env укажите:
#   POSTGRES_PASSWORD=<длинный_пароль>
#   AI_API_CA_BUNDLE=/app/certs/mai-api-ca-chain.pem

# 2. Инициализировать локальные секреты (ключ МАИ передаётся скрыто)
read -rsp 'API-ключ МАИ: ' LLM_API_KEY; echo
export LLM_API_KEY MAI_API_KEY="$LLM_API_KEY"
python3 monitoring/runtime.py --bootstrap
unset LLM_API_KEY MAI_API_KEY
```

### 2. Чистая установка полного защищённого стека

```bash
# Создать внешние сети изоляции
docker network inspect mai-scrape >/dev/null 2>&1 || docker network create mai-scrape
docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring

# Собрать и поднять приложение + логи (Alloy + docker-socket-proxy + Loki)
docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml up -d --build

# Поднять Keycloak и зарегистрировать OIDC-клиент Grafana
bash monitoring/access/keycloak/start.sh
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8080/realms/mai-monitoring -o /dev/null
python3 monitoring/access/keycloak/grafana.py

# Подготовить venv для терминального клиента
python3 -m venv ~/.local/share/mai-monitoring/venv
~/.local/share/mai-monitoring/venv/bin/python -m pip install 'httpx>=0.28,<1'

# Поднять Grafana и создать сервисный Viewer-токен для HolmesGPT
cd monitoring
docker compose -f compose.yaml -f compose.access.yaml -f compose.private.yaml up -d --wait grafana
# Пароль первичного bootstrap-админа Grafana лежит в ~/.config/mai-monitoring/secrets/grafana_bootstrap
python3 holmes/setup_grafana.py
cd ..

# Запустить весь стек (HTTPS на :8443, миграция realm, инициализация revocations, алерты, HolmesGPT)
bash monitoring/start-mvp.sh
```

> Если имя проекта Compose отличается от `mai-agent`, убедитесь, что собранный образ доступен под тегом `mai-agent-backend:latest` (`docker tag <имя_проекта>-backend:latest mai-agent-backend:latest`).

### 3. Повторный запуск и режимы деплоя

- **Стандартный повторный запуск (с HTTPS на `https://localhost:8443`):**
  ```bash
  bash monitoring/start-mvp.sh
  ```
- **Запуск без HTTPS-прокси (прямой доступ на `http://localhost:5173` и `:8000`):**
  ```bash
  MAI_TLS=0 bash monitoring/start-mvp.sh
  ```
- **Включение автоматического ИИ-анализа алертов в `receiver` (расходует токены API МАИ):**
  ```bash
  AUTO_INVESTIGATE=1 bash monitoring/start-mvp.sh
  ```
- **Горизонтальное масштабирование (Redis + 2 реплики `backend` + Nginx session-affinity LB):**
  ```bash
  docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml -f compose.ha.yaml up -d
  ```
- **Проверка развёртывания на чистом сервере:**
  ```bash
  bash scripts/verify_clean_deploy.sh
  ```
- **Остановка без потери данных (не добавляйте `-v`):**
  ```bash
  docker compose -f monitoring/compose.yaml -f monitoring/compose.access.yaml -f monitoring/compose.private.yaml --profile ai down
  docker compose -f docker-compose.yml -f compose.logs.yml -f compose.private.yaml down
  ```

### Порты и точки входа

| Сервис | Адрес (с `compose.tls.yaml`) | Адрес (при `MAI_TLS=0`) | Доступ |
|---|---|---|---|
| **Веб-чат MAI-Agent** | `https://localhost:8443` (редирект с `:8088`) | `http://localhost:5173` | Открыт абитуриентам |
| **Grafana** | `http://localhost:3000` | `http://localhost:3000` | Только через Keycloak SSO |
| **Keycloak Admin** | `http://localhost:8080/admin/` | `http://localhost:8080/admin/` | Только `superadmin` / админ realm |
| **Access API** | `http://127.0.0.1:8100` | `http://127.0.0.1:8100` | Только по JWT (`monitoring-cli`) |
| **PostgreSQL, Loki, Prometheus, Holmes** | Не публикуются наружу | Не публикуются в private-режиме | Только внутри Docker-сетей |

## Руководство сисадмина

### 1. Матрица ролей (Separation of Duties)

| Роль в Keycloak | Доступ в терминальной консоли / Access API | Права в Grafana | Назначение |
|---|---|---|---|
| `viewer` | Статус сервисов, активные алерты, ссылка на Grafana | `Viewer` | Наблюдатель / дежурный 1-й линии |
| `analyst` | Всё из `viewer` + отчёты об инцидентах + **чат с HolmesGPT** | `Viewer` | Аналитик ИБ |
| `ops_admin` | Всё из `analyst` | `Viewer` | Операционный администратор без разрушительных прав в Grafana |
| `superadmin` | Всё из `ops_admin` | `Admin` | Break-glass учётная запись для управления ролями и аварийного восстановления |

### 2. Выдача и изменение ролей в Keycloak

1. Получите первичный пароль администратора Keycloak (только в локальном терминале):
   ```bash
   sed -n 's/^KC_BOOTSTRAP_ADMIN_PASSWORD=//p' ~/.config/mai-monitoring/keycloak.env
   ```
2. Откройте `http://localhost:8080/admin/` и войдите в realm `master`.
3. В верхнем левом меню выберите realm **`mai-monitoring`**.
4. Перейдите в **Users → Add user**:
   - задайте `Username` и обязательно заполните **`Email`** (требуется для входа в Grafana SSO);
   - на вкладке **Credentials → Set password** задайте пароль (от 12 символов, буквы обоих регистров, цифра, спецсимвол);
   - на вкладке **Role mapping → Assign role** переключите фильтр на **Filter by realm roles** и назначьте нужную роль (`viewer`, `analyst`, `ops_admin` или `superadmin`).
5. Для существующих realm после обновлений проекта проверяйте и применяйте миграцию политик:
   ```bash
   python3 monitoring/access/keycloak/register.py --preview
   python3 monitoring/access/keycloak/register.py --migrate
   ```
6. После первичного запуска `setup_grafana.py` рекомендуется отключить HTTP Basic Auth в Grafana (`GF_AUTH_BASIC_ENABLED=false` в окружении при запуске Compose).

### 3. Экстренный отзыв доступа (компрометация сотрудника или админа)

Подробный регламент описан в [docs/RUNBOOK.md](docs/RUNBOOK.md).

1. **Мгновенно отозвать действующие JWT в `access-api`** (не дожидаясь истечения 5-минутного TTL):
   ```bash
   docker compose -f monitoring/compose.yaml -f monitoring/compose.access.yaml -f monitoring/compose.private.yaml \
     run -T --rm --no-deps -v monitoring-lab_revocation_data:/revocations access-api \
     python /gateway/revoke.py --file /revocations/revoked_subjects.json revoke <KEYCLOAK_SUB_UUID>
   ```
   *(Утилита `monitoring/access/revoke.py` также поддерживает команды `list` и `clear <SUB>`.)*
2. **В Keycloak (`http://localhost:8080/admin/`)** открыть пользователя → отключить (**Enabled: Off**) → нажать **Logout all sessions** → снять роли в **Role mapping**.
3. **Проверить аудит действий учётной записи в Loki (Grafana → Explore → Loki):**
   ```logql
   {service=~"mai-access-api|mai-keycloak"}
   ```

### 4. Альтернативный локальный режим на группах Linux (прототип `monitoring.sh`)

Если нужен автономный доступ через Linux-группы (`monitoring_viewer`, `monitoring_analyst`, `monitoring_admin`) без Keycloak:

```bash
cd monitoring
sudo bash access/setup.sh
sudo monitoring-admin set employee01 analyst
sudo monitoring-admin show employee01
sudo monitoring-admin revoke employee01
sudo journalctl -t mai-monitoring -n 30
```

Демо-режим в изолированном контейнере без сети: `bash monitoring/access/demo.sh analyst`.

### 5. Резервное копирование и проверка восстановления

```bash
# Бэкап mai_backend, mai_agent, mai_fis_gia + SQLite events.db + SHA256SUMS (хранение 14 дней)
bash scripts/backup/backup.sh

# Проверка контрольных сумм и структуры дампов без изменения рабочих БД
bash scripts/backup/restore.sh ~/.local/share/mai-monitoring/backups/<TIMESTAMP> --verify-only

# Полное восстановление из бэкапа
bash scripts/backup/restore.sh ~/.local/share/mai-monitoring/backups/<TIMESTAMP>
```

## Терминальный вход и чат с HolmesGPT

Для работы сотрудников предусмотрена интерактивная Bash/TUI-консоль, работающая по OAuth2 Device Flow через Keycloak. Токены хранятся только в оперативной памяти процесса и не записываются на диск.

### Вход из терминала

```bash
bash monitoring/access/login.sh
```

1. Консоль выведет ссылку Keycloak и одноразовый код устройства (и при возможности откроет браузер автоматически, в том числе из WSL через Windows-браузер).
2. Подтвердите вход под своей учётной записью Keycloak.
3. После входа откроется меню консоли:
   - стрелки `↑` / `↓` + `Enter` или прямое нажатие цифры пункта;
   - `1` — статус сервисов (`prometheus`, `grafana`, `alertmanager`, `holmes`);
   - `2` — активные алерты Prometheus;
   - `3` — открыть Grafana в браузере (единый вход через Keycloak SSO);
   - `4` — последние отчёты об инцидентах из SQLite (доступно с роли `analyst`);
   - `5` — **интерактивный чат с ИИ-аналитиком HolmesGPT** (доступно с роли `analyst`);
   - `0` или `q` — безопасный выход (завершает сеанс Keycloak и закрывает сессию Grafana в браузере).

### Работа в чате с HolmesGPT (пункт 5)

| Клавиша | Действие |
|---|---|
| `Enter` | Отправить вопрос аналитика |
| `↑` / `↓` | Прокрутка истории ответов |
| `Ctrl+L` | Начать новый диалог с чистым контекстом |
| `Esc` | Вернуться в меню и удалить контекст диалога на сервере (`DELETE /chat/{cid}`) |

**Примеры полезных запросов:**
- `Открой в Grafana дашборд mai-security, назови первую панель и её точный PromQL.`
- `Проверь p95 задержки LLM и долю ошибок по источникам за последние 15 минут.`
- `Сравни число срабатываний спама и банов по каналам web и telegram за последний час.`

**Ограничения и защита чата:**
- не более **5 вопросов в минуту** на сотрудника, **1 активный запрос** одновременно, длина вопроса до **1500 знаков**;
- контекст хранит до **4 последних пар реплик**, автоматически истекает через **15 минут** бездействия;
- DLP-фильтр автоматически отклоняет (`HTTP 400`) вопросы, содержащие токены, пароли, ключи API, email, телефоны, СНИЛС, паспортные данные или номера карт (включая попытки разбить секрет на несколько реплик);
- аудит обращений пишется в Loki (`{service="mai-access-api"} | json`) без сохранения текста вопросов.

## Алерты и нагрузка

### Настройка порогов алертов по профилям

```bash
python3 monitoring/alerts/configure.py          # создать monitoring/.env.alerts и проверить шаблоны
nano monitoring/.env.alerts                     # выбрать PROFILE или переопределить пороги
python3 monitoring/alerts/configure.py --apply  # прогнать promtool/amtool и безопасно выкатить (с автооткатом при сбое)
```

| Профиль | Traffic RPS | Выдержка | Мин. запросов для 5xx | Спам-порог | Баны сессий |
|---|---:|---|---:|---:|---:|
| `production` | 20 | 2m | 100 | 1 | 1 |
| `development` | 2 | 30s | 10 | 1 | 1 |
| `admission` | 60 | 2m | 200 | 10 | 5 |

### Нагрузочные, Chaos- и Soak-испытания

Все сценарии и контрольные замеры находятся в [scripts/loadtest/README.md](scripts/loadtest/README.md):

```bash
# 1. Изолированный бенчмарк очереди backend + PostgreSQL + Redis (без расходов на API)
bash scripts/loadtest/isolated.sh

# 2. Mock LLM Server (JSON + SSE + инъекция ошибок) и прогон Locust (50 → 2000 пользователей)
python3 scripts/loadtest/mock_llm.py --host 0.0.0.0 --port 8099 --latency-ms 150
locust -f scripts/loadtest/locustfile.py --headless --host http://127.0.0.1:8000 -u 200 -r 20 -t 5m

# 3. Сквозной бенчмарк с настоящим hermes-acp против Mock LLM
python3 scripts/loadtest/hermes_mock_bench.py --base-url http://127.0.0.1:8000 --sessions 4 --turns 3

# 4. Chaos-тест (падение мониторинга, PostgreSQL с автовосстановлением, Redis)
python3 scripts/loadtest/chaos_suite.py --target all

# 5. Soak-тест на утечки памяти
python3 scripts/loadtest/soak_test.py --duration 300 --workers 25 --interval 15 --max-growth-mb 64
```

**Контрольные показатели v0.2.2+ (`isolated.sh`, 1 процесс `backend`, 2 CPU, 1 GiB):** `10/с` — 100% (`p95=1006 мс`), `25/с` — **100%** (`p95=1007 мс`, 0 отказов 503), `50/с` — **100%** (`p95=7188 мс`), `burst 100` — **100%** (`p95=3461 мс`). При остановке всех 8 контейнеров мониторинга `backend` отдал **100/100** `200 OK`; 60-секундный soak-прогон (4 100 запросов) показал плато памяти `+2,3 MiB`.

## Проверки и CI

В репозитории настроен GitHub Actions CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)), который на каждый push и pull request автоматически выполняет:
- **202** unit/integration-теста backend (`tests/`), **22** теста шлюза/Holmes-прокси/DLP/Loki (`monitoring/gateway/`), **8** тестов генератора алертов (`monitoring/alerts/`), **14** тестов консоли и отзыва прав (`monitoring/access/`), **2** теста Mock LLM (`scripts/loadtest/`);
- `promtool check rules`, **4 набора** `promtool test rules` (`alerts`, `detectors`, `performance`, `resources` — 20 правил) и `amtool check-config`;
- сборку фронтенда (`tsc -b && vite build`);
- проверку `docker compose config -q` и скан рабочего дерева на утечку секретов (`gitleaks`).

Локальный прогон правил Prometheus без запуска стека:

```bash
cd monitoring
docker run --rm --network none -v "$PWD:/config:ro" --entrypoint /bin/promtool prom/prometheus:latest \
  test rules /config/alerts.test.yml /config/detectors.test.yml /config/performance.test.yml /config/resources.test.yml
```

## Структура проекта и документация

```text
.
├── .github/workflows/ci.yml     # GitHub Actions CI (тесты, promtool, amtool, frontend, gitleaks)
├── docker-compose.yml           # Основное приложение (postgres, backend, frontend)
├── compose.logs.yml             # Сбор логов (docker-socket-proxy, alloy, loki)
├── compose.private.yaml         # Изоляция портов и Docker secrets для приложения
├── compose.tls.yaml             # Опциональный HTTPS edge-прокси с IP rate-limit
├── compose.ha.yaml              # Опциональный HA-оверлей (Redis + 2 реплики backend + Nginx LB)
├── backend/                     # FastAPI, детекторы, очередь LLM, Redis-адаптер, MCP, Hermes profile
├── frontend/                    # React + TypeScript веб-чат
├── monitoring/                  # Prometheus, Alertmanager, Grafana, HolmesGPT, Keycloak, Access API, консоль
│   ├── access/                  # Терминальная консоль (login.sh), revoke.py, Keycloak realm и скрипты
│   ├── alerts/                  # Генератор профилей алертов (configure.py, *.tpl)
│   ├── dashboards/              # Provisioned-дашборды Grafana (mai-overview, mai-security, mai-incidents)
│   ├── gateway/                 # access-api, holmes_proxy, dlp, receiver
│   ├── ha/                      # Nginx LB с session-affinity по UUID сессии
│   ├── holmes/                  # Конфигурация и безопасный запуск HolmesGPT
│   └── tls/                     # Nginx HTTPS-конфиг и генератор dev-сертификатов
├── observability/               # Конфигурация Grafana Alloy и Loki (retention 14d)
├── scripts/                     # Нагрузочные/chaos/soak-тесты, бэкапы (backup/restore), verify_clean_deploy.sh
├── tests/                       # Pytest-набор (202 теста)
└── docs/                        # Архитектура, развёртывание, ИБ, Runbook и отчёты
```

### Ключевые документы в `docs/` и `monitoring/`
- [docs/SECURITY_HARDENING.md](docs/SECURITY_HARDENING.md) — сетевая изоляция, защита HolmesGPT/DLP, RBAC и аудит админов
- [docs/RUNBOOK.md](docs/RUNBOOK.md) — регламент реагирования на алерты, отзыв прав скомпрометированного админа, бэкапы
- [docs/MONITORING_V02_REPORT.md](docs/MONITORING_V02_REPORT.md) — техническое дополнение к отчёту с замерами v0.2.0–0.2.2
- [monitoring/MVP.md](monitoring/MVP.md) — подробная инструкция локального стенда, алертов P1.1, метрик P1.2 и Redis
- [scripts/loadtest/README.md](scripts/loadtest/README.md) — методика и результаты нагрузочных, Chaos- и Soak-испытаний
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/INCIDENTS.md](docs/INCIDENTS.md), [docs/MODERATION.md](docs/MODERATION.md), [docs/TOKEN_BUDGET.md](docs/TOKEN_BUDGET.md), [docs/TOOL_LOOP.md](docs/TOOL_LOOP.md)
