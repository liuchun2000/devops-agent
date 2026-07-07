from __future__ import annotations

from src.checks.base import BaseCheck
from src.core.exceptions import DevOpsAgentError
from src.core.models import CheckResult, CheckStatus, ExecutionContext, Severity, SystemInfo


def run_checks(
    checks: list[BaseCheck], context: ExecutionContext, system_info: SystemInfo
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for check in checks:
        try:
            results.append(check.run(context, system_info))
        except DevOpsAgentError as exc:
            results.append(
                CheckResult(
                    target=context.target.host,
                    environment_type="unknown",
                    check_id=check.check_id,
                    status=CheckStatus.ERROR,
                    severity=Severity.ERROR,
                    summary="规则执行失败",
                    details={"error": str(exc)},
                )
            )
    return results
