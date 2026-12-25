"""Device Flow login. Keep tokens exclusively in this process."""
import json

import httpx

from auth import KeycloakClient


def main():
    client = KeycloakClient("http://localhost:8080", "monitoring-cli", "mai-monitoring")

    def read(action):
        if not client.is_authenticated() and not client.refresh_access_token():
            raise PermissionError("Войдите повторно")
        r = client.http_client.get("http://127.0.0.1:8100/" + action,
            headers={"Authorization": "Bearer " + client.access_token}, timeout=20)
        r.raise_for_status()
        return r.json()

    try:
        device = client.request_device_code()
        print("Откройте", device["verification_uri"], "и введите код", device["user_code"], flush=True)
        if not client.wait_for_authorization(device):
            raise PermissionError("Вход отменён или истёк срок действия кода")
        while True:
            role = read("me")["role"]
            options = {"1":"status", "2":"alerts", "3":"grafana"}
            if role in ("analyst", "admin"):
                options["4"] = "reports"
            print("\\033[2J\\033[H╭── MAI MONITORING  ·  " + role.upper() + " ──╮")
            print("│ 1  Состояние сервисов\\n│ 2  Алерты\\n│ 3  Grafana")
            if "4" in options:
                print("│ 4  Последние расследования")
            print("╰── 0  Выход ───────────────────╯")
            choice = input("› ").strip()
            if choice in ("q", "0"):
                break
            if choice not in options:
                continue
            print("\\033[2J\\033[H", end="")
            if choice == "3":
                print("http://localhost:3000/d/mai-overview")
            else:
                result = read(options[choice])
                print(json.dumps(result, ensure_ascii=False, indent=2) if result else "Нет событий")
            input("Enter — назад ")
    finally:
        try:
            client.logout()
        except httpx.HTTPError:
            print("Удалённый выход не подтверждён")
        client.close()


if __name__ == "__main__":
    try:
        main()
    except (PermissionError, httpx.HTTPError, EOFError, KeyboardInterrupt) as exc:
        raise SystemExit("Сеанс завершён. " + type(exc).__name__) from None
