"""Keyboard-driven Holmes client. Keep the transcript only while the view is open."""
import curses
if __package__:
    from . import report
else:
    import report

import httpx

ERRORS = {
    401: "Сессия истекла. Войдите повторно.",
    403: "Недостаточно прав для чата.",
    410: "Контекст истёк. Ctrl+L — начать заново.",
    429: "Лимит запросов. Повторите через минуту.",
    502: "HolmesGPT не ответил. Проверьте сервис.",
    504: "Время ожидания истекло. Запрос мог быть обработан.",
}


def chat(ui, request):
    transcript = ["HolmesGPT   /   Grafana + Prometheus",
                  "Что показывает первая панель mai-security?",
                  "Запросы идут в API МАИ. Не вводите секреты и ПДн."]
    draft = ""
    cid = None
    scroll = 0
    cache = None
    jump = False

    def clear():
        if cid:
            try:
                request("DELETE", "chat/" + cid)
            except (httpx.HTTPError, PermissionError):
                return False
        return True

    try:
        while True:
            h, w = ui.win.getmaxyx()
            width = max(8, min(104, w-7))
            count = max(1, h-11)
            key = (width, tuple(transcript))
            if key != cache:
                cache = key
                lines = report.render("\n".join(transcript), width)
                if jump:
                    start = max((i for i, row in enumerate(lines) if row == ("HolmesGPT", "heading")), default=0)
                    scroll = len(lines) - start - count
                    jump = False
            scroll = min(max(0, scroll), max(0, len(lines)-count))
            end = len(lines)-scroll
            visible = lines[max(0, end-count):end]
            tail = report.fit(draft[::-1], width-3)[::-1]
            ui.draw(f"HOLMESGPT   ·   {max(1, end-count+1)}–{end} / {len(lines)}",
                    visible + ["", ("› " + tail + "▏", "heading")],
                    "↑↓ PgUp/PgDn   Enter Отправить   Ctrl+L Очистить   Esc Назад")
            k = ui.win.get_wch()
            if k == "\x1b":
                return
            if k in (curses.KEY_UP, curses.KEY_DOWN):
                scroll += 1 if k == curses.KEY_UP else -1
            elif k in (curses.KEY_PPAGE, curses.KEY_NPAGE):
                scroll += count if k == curses.KEY_PPAGE else -count
            elif k in (curses.KEY_HOME, curses.KEY_END):
                scroll = len(lines) if k == curses.KEY_HOME else 0
            elif k == "\x0c":
                ok = clear()
                cid, draft, scroll = None, "", 0
                transcript = ["Новый диалог" if ok else "Локальная история очищена. Сервер не подтвердил удаление."]
            elif k in (curses.KEY_BACKSPACE, "\x08", "\x7f"):
                draft = draft[:-1]
            elif k in ("\n", "\r", curses.KEY_ENTER) and draft.strip():
                scroll = 0
                ui.draw("HOLMESGPT   ·   Запрос", ["Анализирую данные…", draft[:width]],
                        "Ожидание ответа до 5 минут. Ctrl+C — выход")
                try:
                    result = request("POST", "chat", {"question": draft, "conversation": cid})
                    cid = result["conversation"]
                    transcript.extend(["", "Вы  ·  " + draft, "", "## HolmesGPT\n" + result["answer"]])
                    jump = True
                    draft = ""
                except httpx.HTTPStatusError as exc:
                    transcript.append(ERRORS.get(exc.response.status_code, "Ошибка запроса"))
                except httpx.HTTPError:
                    transcript.append("Нет связи с API. Повтор автоматически не выполняется.")
                transcript = transcript[-40:]
            elif isinstance(k, str) and k.isprintable() and len(draft) < 1500:
                draft += k
                scroll = 0
    finally:
        clear()
