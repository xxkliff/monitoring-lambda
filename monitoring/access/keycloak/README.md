# Локальный стенд Keycloak

Из корня проекта в Ubuntu с Docker Compose и OpenSSL запусти

```bash
cd monitoring/access/keycloak
bash start.sh
docker compose logs --tail 15
```

Открой http://localhost:8080/admin/ и войди в master под временной учётной записью admin.
Первичный пароль можно посмотреть в личном терминале.

```bash
sed -n 's/^KC_BOOTSTRAP_ADMIN_PASSWORD=//p' ~/.config/mai-monitoring/keycloak.env
```

Файл хранится вне проекта. Не публикуй его и вывод docker compose config.
После смены пароля этот файл не обновляется. Повторный запуск не сбрасывает пароль.

В меню выбора realm открой mai-monitoring → Realm roles. Роли viewer, analyst и admin
предназначены для приложения. Они пока не связаны с Linux, Grafana и Bash.
Для проверки создай пользователя в Users, задай пароль в Credentials и назначь
роль viewer в Role mapping. Проверь вход на http://localhost:8080/realms/mai-monitoring/account/
в приватном окне.

Останови стенд командой docker compose down из этой папки. Том с данными сохранится.
Импорт JSON при запуске пропускает существующий realm. Изменения в интерфейсе
не записываются в Git. Для командной работы меняй только обезличенный шаблон.
Режим start-dev с HTTP и встроенной базой предназначен для локальных экспериментов.
