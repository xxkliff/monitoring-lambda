# Мониторинг агента приёмной комиссии МАИ

[Установка и вход](MVP.md) · [Права инструментов и проверки](../docs/MONITORING_P0.md)

На подготовленном стенде из корня проекта выполните
`bash monitoring/start-mvp.sh`, затем `bash monitoring/access/login.sh`.
Используйте оба набора private-настроек Compose. Они подключают файлы
секретов и ограничивают доступ к портам.

## Поиск инцидентов в Grafana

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
