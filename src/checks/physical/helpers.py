from __future__ import annotations

from typing import Any

from src.core.models import (
    CheckResult,
    CheckStatus,
    ExecutionContext,
    Severity,
    SuggestedFixStatus,
    SystemInfo,
)
from src.detectors.system import classify_environment


def environment_type(system_info: SystemInfo) -> str:
    return classify_environment(system_info)


def collection_error(system_info: SystemInfo, key: str) -> str | None:
    return system_info.collection_errors.get(key)


def summary_with_effect(base: str, effect: str, reason: str | None = None) -> str:
    """既有规则保持“建议修改原因”措辞，避免改变已输出 summary 的语义。"""
    summary = f"{base}，作用：{effect}"
    if reason:
        summary = f"{summary}；建议修改原因：{reason}"
    return summary


def summary_with_notes(base: str, effect: str, notes: str | None = None) -> str:
    """只读规则用说明性后缀，不暗示存在自动修复建议。"""
    summary = f"{base}，作用：{effect}"
    if notes:
        summary = f"{summary}；{notes}"
    return summary


def to_number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def worse_status(current: CheckStatus, candidate: CheckStatus) -> CheckStatus:
    order = {CheckStatus.PASS: 0, CheckStatus.WARN: 1, CheckStatus.FAIL: 2}
    return candidate if order[candidate] > order[current] else current


def read_only_result(
    context: ExecutionContext,
    system_info: SystemInfo,
    check_id: str,
    summary: str,
    status: CheckStatus,
    details: dict[str, Any],
    error: str | None = None,
) -> CheckResult:
    """只读规则统一出口：采集失败输出 error + unknown，正常输出 false 且不可自动修复。"""
    if error is not None:
        details["collection_error"] = error
        return CheckResult(
            target=context.target.host,
            environment_type=environment_type(system_info),
            check_id=check_id,
            status=CheckStatus.ERROR,
            severity=Severity.ERROR,
            summary=summary,
            details=details,
            suggested_fix=SuggestedFixStatus.UNKNOWN,
        )
    return CheckResult(
        target=context.target.host,
        environment_type=environment_type(system_info),
        check_id=check_id,
        status=status,
        severity=Severity.INFO if status == CheckStatus.PASS else Severity.WARNING,
        summary=summary,
        details=details,
        suggested_fix=SuggestedFixStatus.FALSE,
    )
