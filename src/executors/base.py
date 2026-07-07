from __future__ import annotations

from abc import ABC, abstractmethod

from src.core.models import CommandResult


class BaseExecutor(ABC):
    @abstractmethod
    def run(self, command: str, timeout: int = 30) -> CommandResult:
        """执行命令并返回统一结果。"""
