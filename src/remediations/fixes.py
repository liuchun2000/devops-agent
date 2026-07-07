from __future__ import annotations

from dataclasses import dataclass

from src.core.models import CheckResult, FixPlanItem


@dataclass(slots=True)
class RemediationDefinition:
    fix_id: str
    check_id: str
    command: str
    effect: str
    impact: str
    failure_handling: str


REMEDIATIONS: dict[str, RemediationDefinition] = {
    "net.ipv4.tcp_syncookies": RemediationDefinition(
        fix_id="fix-enable-tcp-syncookies",
        check_id="kernel.tcp_syncookies",
        command="sudo sysctl -w net.ipv4.tcp_syncookies=1",
        effect="立即启用 TCP SYN cookies",
        impact="增强 SYN flood 防护，通常无副作用",
        failure_handling="命令失败时停止执行，并提示人工检查权限或系统策略",
    ),
    "net.ipv4.ip_forward": RemediationDefinition(
        fix_id="fix-disable-ip-forward",
        check_id="network.ip_forward",
        command="sudo sysctl -w net.ipv4.ip_forward=0",
        effect="关闭 IPv4 转发",
        impact="可能影响依赖路由转发的业务流量",
        failure_handling="命令失败时停止执行，并提示人工检查业务需求与权限",
    ),
}


def build_fix_plan_item(result: CheckResult) -> FixPlanItem | None:
    if result.suggested_fix != "true" and getattr(result.suggested_fix, "value", None) != "true":
        return None
    if not result.suggested_fix_details:
        return None
    definition = REMEDIATIONS.get(result.details.get("setting_key", ""))
    if not definition:
        return None
    return FixPlanItem(
        fix_id=definition.fix_id,
        check_id=definition.check_id,
        target=result.target,
        command=definition.command,
        effect=definition.effect,
        impact=definition.impact,
        failure_handling=definition.failure_handling,
    )
