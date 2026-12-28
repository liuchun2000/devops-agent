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


def build_checks_for_role(role: TargetRole) -> list[BaseCheck]:
    """按用户显式指定的目标角色装配规则，复用基础规则并保留角色差异。"""
    if role == TargetRole.K8S_NODE:
        return build_k8s_node_checks()
    return build_physical_checks()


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
