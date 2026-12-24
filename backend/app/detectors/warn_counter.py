"""Правила начисления баллов одной сессии."""

from dataclasses import dataclass
from typing import ClassVar


@dataclass
class WarnCounter:
    score: int = 0
    warned: bool = False
    warn_limit: ClassVar[int] = 3
    ban_limit: ClassVar[int] = 5

    @property
    def terminated(self) -> bool:
        return self.score >= self.ban_limit

    def add_points(self, points: int) -> None:
        if type(points) is not int or points <= 0:
            raise ValueError("Ожидается положительное целое число баллов")
        if not self.terminated:
            self.score += points

    def check_status(self) -> str:
        if self.terminated:
            return "terminate"
        if self.score >= self.warn_limit and not self.warned:
            return "warn"
        return "allow"

    def reset(self) -> None:
        self.score = 0
        self.warned = False
