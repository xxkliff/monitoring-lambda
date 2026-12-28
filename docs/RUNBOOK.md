# Эксплуатационный Runbook (мониторинг и реагирование на инциденты)

## 1. Реагирование на оповещения Prometheus

| Алерт | Приоритет | Первые действия дежурного |
|---|---|---|
| `MaiAgentDown` | critical | Проверить `docker compose ps backend`, `GET /ready`, логи `backend` и доступность PostgreSQL. |
| `MaiHighErrorRate` | critical | Проверить долю 5xx на `mai-overview`, логи `{service="mai-agent-backend"} \| json \| outcome="error"`, состояние пула БД и Hermes. |
| `MaiLLMUnavailable` | critical | Проверить доступность `https://api-ai.mai.ru/v1`, валидность ключа в `/run/secrets/llm_api_key` и цепочку TLS-сертификатов. |
| `MaiLLMHighLatency` / `MaiLLMErrorRate` | warning | Сравнить источники `hermes` и `moderation` по `mai_llm_errors_total`; при росте `rate_limit` или `timeout` проверить квоту API МАИ. |
| `MaiHTTPHighLatency` / `MaiHTTPOverload` | warning | Сопоставить `mai_http_requests_in_progress` с `mai_llm_request_duration_seconds` и `mai_active_sessions`; проверить `MaiTrafficSpike`. |
| `MaiTrafficSpike` | warning | Проверить, выросли ли одновременно ошибки 5xx и `mai_messages_rate_limited_total` (легитимный пик подачи документов vs всплеск атак). |
| `MaiChatRateLimited` / `MaiSessionTerminated` | warning | Найти связанные события в Loki (`event="security.spam.detected"` / `security.session.terminated`) по `request_id`; не раскрывать текст сообщений. |
| `MaiToolLoop` / `MaiToolErrorRate` | warning | Проверить `mai_tool_calls_per_turn` и события `agent.tool_loop.detected` в Loki; убедиться, что `read_admissions` и `mai_fis_gia` доступны. |
| `MaiTokenBudgetExceeded` | warning | Проверить `scope` (`request`/`window`/`session`) на `mai-security`; при массовых срабатываниях проверить `MaiToolLoop`. |
| `MaiModerationDegraded` | warning | Разделить `result="error"` (сбой API/Circuit Breaker) и `result="limited"` (очередь 8 задач или бюджет токенов модерации). |
| `MaiContainerHighMemory` | warning | Проверить динамику `container_memory_working_set_bytes` по контейнерам; при монотонном росте зафиксировать дамп метрик детекторов. |

## 2. Реагирование на компрометацию администратора мониторинга

1. **Мгновенный отзыв JWT в `access-api`**:
   ```bash
   python3 monitoring/access/revoke.py --file /data/revoked_subjects.json revoke <KEYCLOAK_SUB_UUID>
   ```
2. **Блокировка и завершение всех сессий в Keycloak (под `superadmin`)**:
   * Отключить пользователя (Disable) и нажать **Logout all sessions** в Keycloak Admin Console.
   * Снять роли `ops_admin`/`admin`/`analyst`/`viewer` и при необходимости сбросить TOTP/пароль.
3. **Аудит действий скомпрометированной учётной записи в Loki**:
   ```logql
   {service=~"mai-access-api|mai-keycloak"} |~ "<HASHED_SUBJECT_OR_USERNAME>"
   ```
4. **Проверка целостности**:
   * Убедиться, что provisioned-дашборды и источники данных Grafana не изменялись (`editable: false`, `allowUiUpdates: false`).
   * При подозрении на утечку секретов хоста выполнить ротацию `metrics_token`, `receiver_token`, `grafana_api_key`, `mai_api_key` и `llm_api_key`.

## 3. Резервное копирование и проверка восстановления

```bash
# Создание резервной копии (PostgreSQL + events.db + SHA256SUMS)
bash scripts/backup/backup.sh

# Проверка целостности без изменения рабочих данных
bash scripts/backup/restore.sh ~/.local/share/mai-monitoring/backups/<TIMESTAMP> --verify-only

# Полное восстановление
bash scripts/backup/restore.sh ~/.local/share/mai-monitoring/backups/<TIMESTAMP>
```
