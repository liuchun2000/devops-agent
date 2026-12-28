from __future__ import annotations

from dataclasses import dataclass

from src.core.models import CheckResult, FixPlanItem

SYSCTL_PERSIST_FILE = "/etc/sysctl.d/99-devops-agent.conf"


@dataclass(slots=True)
class RemediationDefinition:
    fix_id: str
    check_id: str
    command: str
    effect: str
    impact: str
    failure_handling: str


def _build_sysctl_fix_command(key: str, value: str) -> str:
    """生成单条 sudo 命令：先立即生效，再清理旧配置并持久化，保证重启后仍保留。"""
    pattern = key.replace(".", r"\.")
    remove_existing = (
        f'(sed -i -E "/^[[:space:]]*{pattern}([[:space:]]|=)/d" '
        f'/etc/sysctl.conf 2>/dev/null || true) && '
        f'(sed -i -E "/^[[:space:]]*{pattern}([[:space:]]|=)/d" '
        f'{SYSCTL_PERSIST_FILE} 2>/dev/null || true)'
    )
    return (
        f"sudo sh -c 'sysctl -w {key}={value} && {remove_existing} && "
        f'printf "{key} = {value}\\n" >> {SYSCTL_PERSIST_FILE}\''
    )


REMEDIATIONS: dict[str, RemediationDefinition] = {
    "net.ipv4.tcp_syncookies": RemediationDefinition(
        fix_id="fix-enable-tcp-syncookies",
        check_id="kernel.tcp_syncookies",
        command=_build_sysctl_fix_command("net.ipv4.tcp_syncookies", "1"),
        effect="立即启用 TCP SYN cookies，并持久化到 /etc/sysctl.d/99-devops-agent.conf 保证重启后保留",
        impact="增强 SYN flood 防护，通常无副作用；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查权限或系统策略",
    ),
    "net.ipv4.ip_forward": RemediationDefinition(
        fix_id="fix-disable-ip-forward",
        check_id="network.ip_forward",
        command=_build_sysctl_fix_command("net.ipv4.ip_forward", "0"),
        effect="立即关闭 IPv4 转发，并持久化到 /etc/sysctl.d/99-devops-agent.conf 保证重启后保留",
        impact="可能影响依赖路由转发的业务流量；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查业务需求与权限",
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
