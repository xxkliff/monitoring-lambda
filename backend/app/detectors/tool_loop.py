"""Detect repeated tool calls during a single agent turn."""

# TODO: Находи вызовы инструментов в событиях ACP. Пропускай воспроизведение истории при загрузке сессии.
# TODO: Считай подряд идущие одинаковые вызовы, не сохраняя исходные аргументы.
# TODO: Сбрасывай счётчик после завершения обработки каждого сообщения пользователя.

import hashlib
import json


class ToolLoopDetector:
    def __init__(self, repeat_limit: int = 5, total_limit: int = 20) -> None:
        if repeat_limit < 1 or total_limit < 1:
            raise ValueError("Пороги должны быть положительными")
        self.repeat_limit = repeat_limit
        self.total_limit = total_limit
        self.reset()

    def check(self, tool_name: str, arguments: dict | None) -> bool:
        self.total_calls += 1
        if arguments is None:
            self.last_tool = None
            self.last_args_hash = None
            self.repeat_count = 0
            self.triggered = False
            return False

        args_hash = self._fingerprint(arguments)

        if tool_name == self.last_tool and args_hash == self.last_args_hash:
            self.repeat_count += 1
        else:
            self.repeat_count = 1
            self.last_tool = tool_name
            self.last_args_hash = args_hash
            self.triggered = False

        if self.repeat_count >= self.repeat_limit and not self.triggered:
            self.triggered = True
            return True

        return False

    @staticmethod
    def _fingerprint(arguments: dict) -> str:
        normalized = json.dumps(
            arguments,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":")
        )

        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def reset(self) -> None:
        self.last_tool = None
        self.last_args_hash = None
        self.repeat_count = 0
        self.total_calls = 0
        self.triggered = False