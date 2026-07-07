from __future__ import annotations

from abc import ABC, abstractmethod

from src.core.models import CheckResult, ExecutionContext, SystemInfo


class BaseCheck(ABC):
    check_id: str

    @abstractmethod
    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        """执行单个规则检查。"""
