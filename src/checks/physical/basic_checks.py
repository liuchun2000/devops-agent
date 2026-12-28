from __future__ import annotations

from dataclasses import dataclass

from src.checks.base import BaseCheck
from src.checks.physical.extended_checks import build_extended_checks
from src.checks.physical.hardware_checks import build_hardware_checks
from src.checks.physical.helpers import (
    collection_error as _collection_error,
    environment_type as _environment_type,
    summary_with_effect as _summary_with_effect,
)
from src.checks.thresholds import threshold_value
from src.checks.k8s_node.node_plugin_checks import build_node_plugin_checks
from src.core.models import (
    CheckResult,
    CheckStatus,
    ExecutionContext,
    Severity,
    SuggestedFix,
    SuggestedFixStatus,
    SystemInfo,
)


def _threshold_result(value: float, threshold: float) -> tuple[CheckStatus, Severity]:
    if value >= threshold:
        return CheckStatus.FAIL, Severity.WARNING
    return CheckStatus.PASS, Severity.INFO


def _resource_result(
    context: ExecutionContext,
    system_info: SystemInfo,
    check_id: str,
    name: str,
    effect: str,
    metric_key: str,
    value: float,
    threshold: float,
) -> CheckResult:
    error = _collection_error(system_info, metric_key)
    details: dict[str, object] = {"threshold": threshold, "actual": value}
    if error:
        details["collection_error"] = error
        status, severity = CheckStatus.ERROR, Severity.ERROR
        suggested_fix = SuggestedFixStatus.UNKNOWN
    else:
        status, severity = _threshold_result(value, threshold)
        suggested_fix = SuggestedFixStatus.UNKNOWN
    return CheckResult(
        target=context.target.host,
        environment_type=_environment_type(system_info),
        check_id=check_id,
        status=status,
        severity=severity,
        summary=_summary_with_effect(name, effect),
        details=details,
        suggested_fix=suggested_fix,
    )


@dataclass(slots=True)
class CPUUsageCheck(BaseCheck):
    check_id: str = "resource.cpu_usage"
    threshold: float = 85.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        return _resource_result(
            context,
            system_info,
            self.check_id,
            "CPU 使用率检查",
            "识别 CPU 是否持续高负载，避免影响业务响应",
            "cpu_usage_percent",
            system_info.cpu_usage_percent,
            self.threshold,
        )


@dataclass(slots=True)
class MemoryUsageCheck(BaseCheck):
    check_id: str = "resource.memory_usage"
    threshold: float = 90.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        return _resource_result(
            context,
            system_info,
            self.check_id,
            "内存使用率检查",
            "识别内存是否逼近上限，避免触发回收或 OOM",
            "memory_usage_percent",
            system_info.memory_usage_percent,
            self.threshold,
        )


@dataclass(slots=True)
class DiskUsageCheck(BaseCheck):
    check_id: str = "resource.disk_usage"
    threshold: float = 85.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        threshold = threshold_value(
            context, "disk_usage_percent", "warn", self.threshold
        )
        return _resource_result(
            context,
            system_info,
            self.check_id,
            "磁盘使用率检查",
            "识别磁盘空间是否紧张，避免写入失败或系统异常",
            "disk_usage_percent",
            system_info.disk_usage_percent,
            threshold,
        )


@dataclass(slots=True)
class PartitionUsageCheck(BaseCheck):
    """逐真实分区判定使用率与 inode 使用率；仅提示清理或扩容，不自动修复。"""

    check_id: str = "resource.partition_usage"
    warn_threshold: float = 85.0
    fail_threshold: float = 90.0
    inode_warn_threshold: float = 85.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        error = _collection_error(system_info, "partitions")
        warn_threshold = threshold_value(
            context, "disk_usage_percent", "warn", self.warn_threshold
        )
        fail_threshold = threshold_value(
            context, "disk_usage_percent", "fail", self.fail_threshold
        )
        inode_warn_threshold = threshold_value(
            context, "disk_usage_percent", "warn", self.inode_warn_threshold
        )
        real_partitions = [
            item for item in system_info.partitions if not item.get("virtual")
        ]
        details: dict[str, object] = {
            "threshold": {
                "warn": warn_threshold,
                "fail": fail_threshold,
                "inode_warn": inode_warn_threshold,
            },
            "partitions": real_partitions,
            "abnormal_partitions": [],
        }
        if error or not real_partitions:
            details["collection_error"] = error or "partitions_unavailable"
            return CheckResult(
                target=context.target.host,
                environment_type=_environment_type(system_info),
                check_id=self.check_id,
                status=CheckStatus.ERROR,
                severity=Severity.ERROR,
                summary=_summary_with_effect(
                    "全分区使用率检查",
                    "识别非虚拟分区与 inode 空间紧张，避免数据盘写入失败或业务中断",
                ),
                details=details,
                suggested_fix=SuggestedFixStatus.UNKNOWN,
            )

        abnormal: list[dict[str, object]] = []
        worst_status = CheckStatus.PASS
        for partition in real_partitions:
            used = _partition_percent(partition, "used_percent")
            inode_used = _partition_percent(partition, "inode_used_percent")
            status = CheckStatus.PASS
            if used >= fail_threshold:
                status = CheckStatus.FAIL
            elif used >= warn_threshold or inode_used >= inode_warn_threshold:
                status = CheckStatus.WARN
            if status != CheckStatus.PASS:
                abnormal.append({**partition, "status": status.value})
                if status == CheckStatus.FAIL:
                    worst_status = CheckStatus.FAIL
                elif worst_status == CheckStatus.PASS:
                    worst_status = CheckStatus.WARN

        details["abnormal_partitions"] = abnormal
        reason = (
            f"存在 {len(abnormal)} 个异常分区，需人工确认清理或扩容" if abnormal else None
        )
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=worst_status,
            severity=Severity.INFO if worst_status == CheckStatus.PASS else Severity.WARNING,
            summary=_summary_with_effect(
                "全分区使用率检查",
                "识别非虚拟分区与 inode 空间紧张，避免数据盘写入失败或业务中断",
                reason,
            ),
            details=details,
            suggested_fix=SuggestedFixStatus.FALSE,
        )


def _partition_percent(partition: dict[str, object], key: str) -> float:
    try:
        return float(partition.get(key, 0))
    except (TypeError, ValueError):
        return 0.0


@dataclass(slots=True)
class DefaultInterfaceCheck(BaseCheck):
    check_id: str = "network.default_interface"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        error = _collection_error(system_info, "network_default_interface")
        details: dict[str, object] = {"interface": system_info.network_default_interface}
        if error:
            details["collection_error"] = error
            status, severity = CheckStatus.ERROR, Severity.ERROR
            suggested_fix = SuggestedFixStatus.UNKNOWN
        elif system_info.network_default_interface:
            status, severity = CheckStatus.PASS, Severity.INFO
            suggested_fix = SuggestedFixStatus.UNKNOWN
        else:
            status, severity = CheckStatus.FAIL, Severity.ERROR
            suggested_fix = SuggestedFixStatus.FALSE
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=status,
            severity=severity,
            summary=_summary_with_effect("默认网络接口检查", "确认主机具备默认出站网络路径"),
            details=details,
            suggested_fix=suggested_fix,
        )


@dataclass(slots=True)
class SysctlValueCheck(BaseCheck):
    check_id: str
    setting_key: str
    expected_value: str
    description: str
    impact: str

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        actual = system_info.sysctl.get(self.setting_key)
        error = (
            _collection_error(system_info, self.setting_key)
            or _collection_error(system_info, "sysctl")
        )
        details: dict[str, object] = {
            "setting_key": self.setting_key,
            "expected": self.expected_value,
            "actual": actual,
        }
        if error or actual in (None, "", "unknown"):
            reason = error or "sysctl_unavailable"
            details["collection_error"] = reason
            return CheckResult(
                target=context.target.host,
                environment_type=_environment_type(system_info),
                check_id=self.check_id,
                status=CheckStatus.ERROR,
                severity=Severity.ERROR,
                summary=_summary_with_effect(
                    self.description,
                    self.impact,
                    f"参数 {self.setting_key} 采集失败（{reason}），无法判断是否建议修改",
                ),
                details=details,
                suggested_fix=SuggestedFixStatus.UNKNOWN,
            )

        if actual == self.expected_value:
            return CheckResult(
                target=context.target.host,
                environment_type=_environment_type(system_info),
                check_id=self.check_id,
                status=CheckStatus.PASS,
                severity=Severity.INFO,
                summary=_summary_with_effect(self.description, self.impact),
                details=details,
                suggested_fix=SuggestedFixStatus.FALSE,
            )

        fix = SuggestedFix(
            fix_id=f"fix-{self.check_id}",
            description=f"将 {self.setting_key} 调整为 {self.expected_value}",
            command_preview=f"sysctl -w {self.setting_key}={self.expected_value}",
            effect="立即生效，重启后需结合持久化配置",
            impact=self.impact,
            can_auto_fix=True,
        )
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=CheckStatus.FAIL,
            severity=Severity.WARNING,
            summary=_summary_with_effect(
                self.description,
                self.impact,
                f"当前值 {actual} 不符合期望值 {self.expected_value}",
            ),
            details=details,
            suggested_fix=SuggestedFixStatus.TRUE,
            suggested_fix_details=fix,
            can_auto_fix=True,
        )


def build_physical_checks(include_hardware: bool = True) -> list[BaseCheck]:
    """基础主机规则；硬件巡检仅在物理事实场景装配，由调用方按环境过滤。"""
    checks: list[BaseCheck] = [
        CPUUsageCheck(),
        MemoryUsageCheck(),
        DiskUsageCheck(),
        PartitionUsageCheck(),
        DefaultInterfaceCheck(),
        SysctlValueCheck(
            check_id="kernel.tcp_syncookies",
            setting_key="net.ipv4.tcp_syncookies",
            expected_value="1",
            description="检查 TCP SYN cookies 是否启用",
            impact="增强抗 SYN flood 能力，通常为安全推荐值",
        ),
        SysctlValueCheck(
            check_id="network.ip_forward",
            setting_key="net.ipv4.ip_forward",
            expected_value="0",
            description="检查 IPv4 转发是否关闭",
            impact="关闭后可能影响依赖路由转发的节点行为",
        ),
    ]
    checks.extend(build_extended_checks())
    if include_hardware:
        checks.extend(build_hardware_checks())
    return checks


def build_k8s_node_checks(include_hardware: bool = True) -> list[BaseCheck]:
    """k8s-node 角色在基础规则之上补充最小必需的网络参数与节点插件协同规则。"""
    return build_physical_checks(include_hardware=include_hardware) + [
        SysctlValueCheck(
            check_id="k8s.bridge_nf_call_iptables",
            setting_key="net.bridge.bridge-nf-call-iptables",
            expected_value="1",
            description="检查 bridge 流量是否进入 iptables",
            impact="影响 kube-proxy iptables 模式下的 Service 流量转发",
        ),
        SysctlValueCheck(
            check_id="k8s.bridge_nf_call_ip6tables",
            setting_key="net.bridge.bridge-nf-call-ip6tables",
            expected_value="1",
            description="检查 bridge 流量是否进入 ip6tables",
            impact="影响 IPv6 Service 流量转发",
        ),
        SysctlValueCheck(
            check_id="k8s.conntrack_tcp_be_liberal",
            setting_key="net.netfilter.nf_conntrack_tcp_be_liberal",
            expected_value="1",
            description="检查 conntrack 是否放行乱序 TCP 包",
            impact="减少高负载下乱序包被 conntrack 拦截的风险",
        ),
    ] + build_node_plugin_checks()
