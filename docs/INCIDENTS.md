# Журнал инцидентов

Ветка feat/logging-integration объединяет обработку событий ACP и метрики детекторов.
Валидатор log_incident создаёт incident_id. Обёртка report_incident при ошибке
валидации пишет incident.validation_failed без исходных значений и не прерывает чат.
События сохраняют request_id и псевдоним conversation_id в контексте сообщения.

| Событие | Условие |
|---|---|
| security.spam.detected | Пересечение порога спама |
| security.profanity.detected | Совпадение по словарю или подтверждение моделью |
| security.session.warned | Первое предупреждение |
| security.session.terminated | Закрытие сессии |
| agent.tool_loop.detected | Серия одинаковых вызовов |
| agent.tool_limit.reached | Достижение лимита инструментов |
| agent.token_budget.exceeded | Превышение за ответ, окно или сессию |
| agent.request.blocked | Отказ в запросе по бюджету |

В журнал не передаются тексты, аргументы инструментов и их отпечатки.
Фоновая модерация может завершиться после message.finished. Для сопоставления
используйте request_id. Поиск в Loki после настройки доставки по docs/DEPLOYMENT.md:

```logql
{service="mai-agent-backend"} | json | incident_id != ""
```

Для обоих проектов Compose нужна общая сеть monitoring.
Перед первым запуском выполните `docker network inspect monitoring >/dev/null 2>&1 || docker network create monitoring`.
Проверено с OpenTelemetry API 1.45.1 и FastAPI 0.165.1 и 0.168.4.
