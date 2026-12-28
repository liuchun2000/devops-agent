from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from src.core.models import CheckResult, FixPlanItem, RiskLevel

SYSCTL_PERSIST_FILE = "/etc/sysctl.d/99-devops-agent.conf"
SYSCTL_CONF_FILE = "/etc/sysctl.conf"
SYSCTL_BACKUP_SUFFIX = ".devops-agent.bak"
SYSCTL_BACKUP_FILES = (SYSCTL_CONF_FILE, SYSCTL_PERSIST_FILE)
BACKUP_EFFECT_NOTE = f"修改前将现有配置文件备份为 <原路径>{SYSCTL_BACKUP_SUFFIX}"


@dataclass(slots=True)
class RemediationDefinition:
    fix_id: str
    check_id: str
    command: str
    effect: str
    impact: str
    failure_handling: str
    risk_level: RiskLevel
    backup_files: tuple[str, ...] = SYSCTL_BACKUP_FILES


def _build_backup_step() -> str:
    """在任何文件修改前备份现有配置；备份失败立即停止，保证每次变更都有回滚副本。"""
    files = " ".join(SYSCTL_BACKUP_FILES)
    return (
        f'for f in {files}; do '
        f'if [ -f "$f" ]; then cp -a "$f" "$f{SYSCTL_BACKUP_SUFFIX}" || exit 1; fi; done'
    )


def _build_sysctl_fix_command(key: str, value: str) -> str:
    """生成单条 sudo 命令：先备份并立即生效，再清理旧配置并持久化，保证重启后仍保留。"""
    pattern = key.replace(".", r"\.")
    remove_existing = (
        f'(sed -i -E "/^[[:space:]]*{pattern}([[:space:]]|=)/d" '
        f'{SYSCTL_CONF_FILE} 2>/dev/null || true) && '
        f'(sed -i -E "/^[[:space:]]*{pattern}([[:space:]]|=)/d" '
        f'{SYSCTL_PERSIST_FILE} 2>/dev/null || true)'
    )
    return (
        f"sudo sh -c '{_build_backup_step()} && sysctl -w {key}={value} && {remove_existing} && "
        f'printf "{key} = {value}\\n" >> {SYSCTL_PERSIST_FILE}\''
    )


def _build_sysctl_rollback_command(key: str, actual: str | None) -> str:
    """生成回滚命令：从备份恢复配置文件，并在实际值可安全引用时恢复 sysctl 生效值。"""
    files = " ".join(SYSCTL_BACKUP_FILES)
    restore = (
        f'for f in {files}; do '
        f'if [ -f "$f{SYSCTL_BACKUP_SUFFIX}" ]; then '
        f'cp -a "$f{SYSCTL_BACKUP_SUFFIX}" "$f" || exit 1; fi; done'
    )
    if actual and re.fullmatch(r"[A-Za-z0-9._/-]+", actual):
        restore += f" && sysctl -w {key}={shlex.quote(actual)}"
    return f"sudo sh -c '{restore}'"


REMEDIATIONS: dict[str, RemediationDefinition] = {
    "net.ipv4.tcp_syncookies": RemediationDefinition(
        fix_id="fix-enable-tcp-syncookies",
        check_id="kernel.tcp_syncookies",
        command=_build_sysctl_fix_command("net.ipv4.tcp_syncookies", "1"),
        effect=(
            "立即启用 TCP SYN cookies，并持久化到 /etc/sysctl.d/99-devops-agent.conf "
            f"保证重启后保留；{BACKUP_EFFECT_NOTE}"
        ),
        impact="增强 SYN flood 防护，通常无副作用；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查权限或系统策略",
        risk_level=RiskLevel.LOW,
    ),
    "net.ipv4.ip_forward": RemediationDefinition(
        fix_id="fix-disable-ip-forward",
        check_id="network.ip_forward",
        command=_build_sysctl_fix_command("net.ipv4.ip_forward", "0"),
        effect=(
            "立即关闭 IPv4 转发，并持久化到 /etc/sysctl.d/99-devops-agent.conf "
            f"保证重启后保留；{BACKUP_EFFECT_NOTE}"
        ),
        impact="可能影响依赖路由转发的业务流量；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查业务需求与权限",
        risk_level=RiskLevel.HIGH,
    ),
    "net.bridge.bridge-nf-call-iptables": RemediationDefinition(
        fix_id="fix-enable-bridge-nf-call-iptables",
        check_id="k8s.bridge_nf_call_iptables",
        command=_build_sysctl_fix_command("net.bridge.bridge-nf-call-iptables", "1"),
        effect=(
            "立即启用 bridge 流量进入 iptables，并持久化到 /etc/sysctl.d/99-devops-agent.conf "
            f"保证重启后保留；{BACKUP_EFFECT_NOTE}"
        ),
        impact="影响 bridge 上的转发流量经过 iptables 规则链，通常为 Kubernetes 节点必需配置；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查 br_netfilter 内核模块是否加载及权限",
        risk_level=RiskLevel.MEDIUM,
    ),
    "net.bridge.bridge-nf-call-ip6tables": RemediationDefinition(
        fix_id="fix-enable-bridge-nf-call-ip6tables",
        check_id="k8s.bridge_nf_call_ip6tables",
        command=_build_sysctl_fix_command("net.bridge.bridge-nf-call-ip6tables", "1"),
        effect=(
            "立即启用 bridge 流量进入 ip6tables，并持久化到 /etc/sysctl.d/99-devops-agent.conf "
            f"保证重启后保留；{BACKUP_EFFECT_NOTE}"
        ),
        impact="影响 IPv6 bridge 流量经过 ip6tables 规则链，通常为 Kubernetes 节点必需配置；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查 br_netfilter 内核模块是否加载及权限",
        risk_level=RiskLevel.MEDIUM,
    ),
    "net.netfilter.nf_conntrack_tcp_be_liberal": RemediationDefinition(
        fix_id="fix-enable-conntrack-tcp-be-liberal",
        check_id="k8s.conntrack_tcp_be_liberal",
        command=_build_sysctl_fix_command("net.netfilter.nf_conntrack_tcp_be_liberal", "1"),
        effect=(
            "立即启用 conntrack 放行乱序 TCP 包，并持久化到 /etc/sysctl.d/99-devops-agent.conf "
            f"保证重启后保留；{BACKUP_EFFECT_NOTE}"
        ),
        impact="减少高负载下乱序包被 conntrack 丢弃的风险，通常无副作用；会移除 /etc/sysctl.conf 中同名配置项以避免覆盖持久化结果",
        failure_handling="任一子步骤失败时立即停止，并提示人工检查 nf_conntrack 内核模块是否加载及权限",
        risk_level=RiskLevel.LOW,
    ),
}


def build_fix_plan_item(result: CheckResult) -> FixPlanItem | None:
    if result.suggested_fix != "true" and getattr(result.suggested_fix, "value", None) != "true":
        return None
    if not result.suggested_fix_details:
        return None
    setting_key = result.details.get("setting_key", "")
    definition = REMEDIATIONS.get(setting_key)
    if not definition:
        return None
    actual = result.details.get("actual")
    return FixPlanItem(
        fix_id=definition.fix_id,
        check_id=definition.check_id,
        target=result.target,
        command=definition.command,
        effect=definition.effect,
        impact=definition.impact,
        failure_handling=definition.failure_handling,
        risk_level=definition.risk_level,
        backup_files=list(definition.backup_files),
        rollback_command=_build_sysctl_rollback_command(
            setting_key, actual if isinstance(actual, str) else None
        ),
    )
