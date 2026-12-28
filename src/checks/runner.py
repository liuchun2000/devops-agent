from __future__ import annotations

from src.checks.base import BaseCheck
from src.checks.physical.basic_checks import build_k8s_node_checks, build_physical_checks
from src.core.exceptions import DevOpsAgentError
from src.core.models import (
    CheckResult,
    CheckStatus,
    ExecutionContext,
    Severity,
    SystemInfo,
    TargetRole,
)
from src.detectors.system import classify_environment


def build_checks_for_role(
    role: TargetRole, environment_type: str | None = None
) -> list[BaseCheck]:
    """按用户显式指定的目标角色装配规则，复用基础规则并保留角色差异。

    硬件巡检只适用于物理事实：VM 角色始终不装配；physical/k8s-node 角色若运行时
    探测结果是 vm，也会由本函数过滤掉，避免把物理机指标套到虚拟机上。
    """
    include_hardware = role != TargetRole.VM and environment_type != "vm"
    if role == TargetRole.K8S_NODE:
        return build_k8s_node_checks(include_hardware=include_hardware)
    return build_physical_checks(include_hardware=include_hardware)


def run_checks(
    checks: list[BaseCheck], context: ExecutionContext, system_info: SystemInfo
) -> list[CheckResult]:
    results: list[CheckResult] = []
    environment_type = classify_environment(system_info)
    for check in checks:
        try:
            results.append(check.run(context, system_info))
        except DevOpsAgentError as exc:
            results.append(
                CheckResult(
                    target=context.target.host,
                    environment_type=environment_type,
                    check_id=check.check_id,
                    status=CheckStatus.ERROR,
                    severity=Severity.ERROR,
                    summary="规则执行失败",
                    details={"error": str(exc)},
                )
            )
    return results
