from __future__ import annotations

from abc import ABC, abstractmethod

from src.core.models import CheckResult, ClusterInfo, ExecutionContext, SystemInfo


class BaseCheck(ABC):
    check_id: str

    @abstractmethod
    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        """执行单个规则检查。"""


class BaseClusterCheck(ABC):
    check_id: str

    @abstractmethod
    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        """执行单个集群级只读规则。"""
