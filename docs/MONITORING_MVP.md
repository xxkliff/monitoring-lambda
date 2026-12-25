# Лабораторный стенд мониторинга

[Установка и сценарий демонстрации](../monitoring/MVP.md)

Сотрудник входит через Device Flow в Keycloak. Терминал обращается к Access API,
а Grafana использует собственный OAuth-клиент и общий вход. Viewer видит состояние
и алерты. Analyst и admin могут читать отчёты и задавать вопросы через POST /chat.
DELETE /chat/{cid} удаляет контекст только для владельца. В Grafana аналитик имеет Viewer.
Сервисная учётная запись Holmes читает панели, данные Prometheus доступны ему внутри Docker.

Prometheus проверяет семь правил, включая недоступность метрик в течение минуты.
Alertmanager отправляет сообщения во внутренний receiver. Автоматические запросы к модели
выключены по умолчанию. Alloy доставляет в Loki события приложения и аудит Access API.

## Проверка из каталога monitoring

- Клиент — из access/client выполнить `~/.local/share/mai-monitoring/venv/bin/python -m unittest discover`.
- Шлюз — `docker exec monitoring-lab-access-api-1 python -m unittest test_gateway test_chat`.
- Живая проверка с расходом токенов — `docker exec -e LIVE_HOLMES=1 monitoring-lab-access-api-1 python -m unittest test_chat.ChatTests.test_grafana`.
  Только процесс теста подписывает синтетический JWT временным ключом. Проверяются маршрут,
  реальный вызов Holmes и совпадение PromQL с первой панелью mai-security.
- После изменения Python-модулей шлюза перезапустите контейнер access-api.

Не предназначено для общего сервера без TLS, ограничения доступа к Docker, замены
начальных паролей и перевода Keycloak из start-dev. Закрытие портов не изолирует
сервисы от администраторов Docker и контейнеров в общей сети.
