"""Device Flow login. Keep tokens exclusively in this process."""
import curses
import textwrap
from time import monotonic
import json
import os
import sys
import subprocess
import webbrowser
from urllib.parse import urlsplit

import httpx

if __package__:
    from .chat_ui import chat
    from . import report
    from .auth import KeycloakClient
else:
    from chat_ui import chat
    import report
    from auth import KeycloakClient


def open_login(device, base_url):
    url = device.get("verification_uri_complete") or device["verification_uri"]
    if urlsplit(url)[:2] != urlsplit(base_url)[:2]:
        raise ValueError("Unexpected Keycloak address")
    return open_browser(url)


def open_browser(url):
    try:
        if os.environ.get("WSL_DISTRO_NAME"):
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "Start-Process -FilePath ([Console]::ReadLine()) -ErrorAction Stop"],
                input=url + "\n", text=True, timeout=10, capture_output=True,
            )
            return result.returncode == 0
        return webbrowser.open(url)
    except (OSError, subprocess.TimeoutExpired, webbrowser.Error):
        return False



class Screen:
    def __init__(self, win):
        self.win = win
        curses.set_escdelay(60)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.accent = curses.A_BOLD
        self.focus = curses.A_REVERSE
        if curses.has_colors():
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_CYAN)
            self.accent |= curses.color_pair(1)
            self.focus = curses.color_pair(2) | curses.A_BOLD

    def draw(self, title, rows, hint, selected=-1):
        win = self.win
        win.erase()
        h, w = win.getmaxyx()
        width = min(108 if any(isinstance(r, tuple) for r in rows) else 68, w - 3)
        x = max(0, (w - width - 2) // 2)
        y = max(0, (h - len(rows) - 9) // 2)

        def line(label="", style=0, border=None):
            nonlocal y
            if y < h and width > 0:
                if border:
                    win.addstr(y, x, border[0] + "─" * width + border[1], self.accent)
                else:
                    win.addstr(y, x, "│", self.accent)
                    label = report.fit(label, width)
                    win.addstr(y, x+1, label + " " * (width-report.cells(label)), style)
                    win.addstr(y, x+width+1, "│", self.accent)
            y += 1

        line(border="╭╮")
        if width >= 43 and h >= len(rows) + 9:
            line(r"  █\/█  ▄▀▀▄  ▀█▀     MAI  /  MONITORING", self.accent)
            line("  █  █  █▀▀█  ▄█▄     Консоль мониторинга", self.accent)
        line("  " + title, curses.A_BOLD)
        line(border="├┤")
        for i, row in enumerate(rows):
            if isinstance(row, tuple):
                value, kind = row
                style = {"heading": self.accent, "code": curses.A_BOLD}.get(kind, 0)
                line("  " + value, style)
                continue
            line(("  ▸  " if selected == i else "     ") + row,
                 self.focus if selected == i else 0)
        line(border="├┤")
        line("  " + hint, self.accent)
        line(border="╰╯")
        win.refresh()

    def menu(self, title, items, pos=0):
        while True:
            self.draw(title, [k + "   " + name for k, name in items],
                      "↑ ↓  Выбор    Enter  Открыть    Esc  Выход", pos)
            key = self.win.get_wch()
            if key in ("\x1b", "q", "й", "0"):
                return "0"
            if key in ("\n", "\r", curses.KEY_ENTER):
                return items[pos][0]
            if key in (curses.KEY_UP, curses.KEY_DOWN):
                pos = (pos + (1 if key == curses.KEY_DOWN else -1)) % len(items)
            for k, _ in items:
                if key == k or (k == "M" and key in ("m", "ь")):
                    return k

    def wait(self, seconds):
        end = monotonic() + seconds
        try:
            while monotonic() < end:
                self.win.timeout(max(1, int((end - monotonic()) * 1000)))
                try:
                    if self.win.get_wch() in ("\x1b", "q", "й", "0"):
                        raise KeyboardInterrupt
                except curses.error:
                    continue
        finally:
            self.win.timeout(-1)

    def page(self, title, text, markdown=False):
        offset = 0
        while True:
            h, w = self.win.getmaxyx()
            if markdown:
                rows = report.render(text, min(104, w-7))
            else:
                rows = []
                for line in text.splitlines():
                    rows.extend(textwrap.wrap(line, max(1, min(68, w-3)-6)) or [""])
            count = max(1, h - 9)
            offset = min(max(0, offset), max(0, len(rows)-count))
            self.draw(title, rows[offset:offset+count], "↑ ↓  Прокрутка    Enter / Esc  Назад")
            key = self.win.get_wch()
            if key in ("\n", "\r", "\x1b", "q", "й", curses.KEY_ENTER):
                return
            offset += {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: count,
                       curses.KEY_PPAGE: -count}.get(key, 0)


GRAFANA_LOGOUT = "http://localhost:3000/logout"


def end_session(client, signed_in, notices):
    try:
        client.logout()
    except httpx.HTTPError:
        notices.append("Keycloak не подтвердил выход. Проверьте сессию в браузере.")
    finally:
        client.close()
        if signed_in:
            if open_browser(GRAFANA_LOGOUT):
                notices.append("Запрос выхода из Grafana отправлен в основной браузер.")
            else:
                notices.append("Завершите сеанс Grafana вручную: " + GRAFANA_LOGOUT)


def main(win, notices):
    ui = Screen(win)
    client = KeycloakClient("http://localhost:8080", "monitoring-cli", "mai-monitoring")

    def request(method, action, data=None):
        if not client.is_authenticated() and not client.refresh_access_token():
            raise PermissionError("Войдите повторно")
        r = client.http_client.request(method, "http://127.0.0.1:8100/" + action, json=data,
            headers={"Authorization": "Bearer " + client.access_token}, timeout=325 if method == "POST" else 20)
        r.raise_for_status()
        return r.json()

    signed_in = False
    try:
        choice = ui.menu("KEYCLOAK   ·   Вход сотрудника", [
            ("↵", "Войти через браузер"), ("M", "Ввести код вручную"), ("0", "Выход")])
        if choice == "0":
            return
        ui.draw("KEYCLOAK", ["Получаем код входа…"], "Ctrl+C  Отмена")
        device = client.request_device_code()
        manual = choice == "M" or not open_login(device, client.base_url)
        rows = ["Ожидание подтверждения в Keycloak"]
        if manual:
            rows += textwrap.wrap(device["verification_uri"], max(1, min(62, win.getmaxyx()[1]-9)))
        rows.append("Код   " + device["user_code"])
        ui.draw("KEYCLOAK   ·   Вход сотрудника", rows, "Esc  Отмена")
        if not client.wait_for_authorization(device, pause=ui.wait):
            raise PermissionError("Вход отменён или код истёк")
        signed_in = True
        pos = 0
        while True:
            role = request("GET", "me")["role"]
            items = [("1", "Состояние сервисов"), ("2", "Алерты Prometheus"), ("3", "Открыть Grafana")]
            if role in ("analyst", "admin", "ops_admin", "superadmin"):
                items.append(("4", "Последние расследования"))
                items.append(("5", "Чат с HolmesGPT"))
            items.append(("0", "Завершить сеанс"))
            choice = ui.menu("KEYCLOAK   ·   " + role.upper(), items, min(pos, len(items)-1))
            if choice == "0":
                break
            pos = int(choice)-1
            if choice == "5":
                chat(ui, request)
                continue
            title = items[pos][1]
            ui.draw(title, ["Загрузка…"], "Ctrl+C  Выход")
            if choice == "3":
                url = "http://localhost:3000/d/mai-overview"
                text = ("Дашборд отправлен в браузер" if open_browser(url) else "Откройте вручную") + "\n" + url
            else:
                result = request("GET", {"1":"status", "2":"alerts", "4":"reports"}[choice])
                text = json.dumps(result, ensure_ascii=False, indent=2) if result else "Нет событий"
            if choice == "4" and result:
                text = "\n\n".join(
                    f"## {r['name']}   ·   {r['status']}\n{r['utc']} UTC   ·   {r['state']}\n\n"
                    + (r.get("summary") or "Нет заключения") for r in result)
            ui.page(title, text, markdown=choice == "4")
    finally:
        end_session(client, signed_in, notices)


if __name__ == "__main__":
    try:
        notices = []
        try:
            curses.wrapper(main, notices)
        finally:
            for notice in notices:
                print(notice, file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        pass
    except (PermissionError, httpx.HTTPError) as exc:
        raise SystemExit("Сеанс завершён. " + type(exc).__name__) from None
