from __future__ import annotations

from dataclasses import dataclass

from src.checks.base import BaseCheck
from src.core.models import (
    CheckResult,
    CheckStatus,
    ExecutionContext,
    Severity,
    SuggestedFix,
    SuggestedFixStatus,
    SystemInfo,
)


def _environment_type(system_info: SystemInfo) -> str:
    return "vm" if system_info.target_role == "vm" else "physical"


def _summary_with_effect(base: str, effect: str, reason: str | None = None) -> str:
    summary = f"{base}，作用：{effect}"
    if reason:
        summary = f"{summary}；建议修改原因：{reason}"
    return summary


def _threshold_result(value: float, threshold: float) -> tuple[CheckStatus, Severity]:
    if value >= threshold:
        return CheckStatus.FAIL, Severity.WARNING
    return CheckStatus.PASS, Severity.INFO


@dataclass(slots=True)
class CPUUsageCheck(BaseCheck):
    check_id: str = "resource.cpu_usage"
    threshold: float = 85.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        status, severity = _threshold_result(
            system_info.cpu_usage_percent, self.threshold
        )
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=status,
            severity=severity,
            summary=_summary_with_effect("CPU 使用率检查", "识别 CPU 是否持续高负载，避免影响业务响应"),
            details={
                "threshold": self.threshold,
                "actual": system_info.cpu_usage_percent,
            },
            suggested_fix=SuggestedFixStatus.UNKNOWN,
        )


@dataclass(slots=True)
class MemoryUsageCheck(BaseCheck):
    check_id: str = "resource.memory_usage"
    threshold: float = 90.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        status, severity = _threshold_result(
            system_info.memory_usage_percent, self.threshold
        )
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=status,
            severity=severity,
            summary=_summary_with_effect("内存使用率检查", "识别内存是否逼近上限，避免触发回收或 OOM"),
            details={
                "threshold": self.threshold,
                "actual": system_info.memory_usage_percent,
            },
            suggested_fix=SuggestedFixStatus.UNKNOWN,
        )


@dataclass(slots=True)
class DiskUsageCheck(BaseCheck):
    check_id: str = "resource.disk_usage"
    threshold: float = 85.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        status, severity = _threshold_result(
            system_info.disk_usage_percent, self.threshold
        )
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=status,
            severity=severity,
            summary=_summary_with_effect("磁盘使用率检查", "识别磁盘空间是否紧张，避免写入失败或系统异常"),
            details={
                "threshold": self.threshold,
                "actual": system_info.disk_usage_percent,
            },
            suggested_fix=SuggestedFixStatus.UNKNOWN,
        )


@dataclass(slots=True)
class DefaultInterfaceCheck(BaseCheck):
    check_id: str = "network.default_interface"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        status = CheckStatus.PASS if system_info.network_default_interface else CheckStatus.FAIL
        severity = Severity.INFO if status == CheckStatus.PASS else Severity.ERROR
        return CheckResult(
            target=context.target.host,
            environment_type=_environment_type(system_info),
            check_id=self.check_id,
            status=status,
            severity=severity,
            summary=_summary_with_effect("默认网络接口检查", "确认主机具备默认出站网络路径"),
            details={"interface": system_info.network_default_interface},
            suggested_fix=SuggestedFixStatus.UNKNOWN if status == CheckStatus.PASS else SuggestedFixStatus.FALSE,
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
        if actual == self.expected_value:
            return CheckResult(
                target=context.target.host,
                environment_type=_environment_type(system_info),
                check_id=self.check_id,
                status=CheckStatus.PASS,
                severity=Severity.INFO,
                summary=_summary_with_effect(self.description, self.impact),
                details={
                    "setting_key": self.setting_key,
                    "expected": self.expected_value,
                    "actual": actual,
                },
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
            details={
                "setting_key": self.setting_key,
                "expected": self.expected_value,
                "actual": actual,
            },
            suggested_fix=SuggestedFixStatus.TRUE,
            suggested_fix_details=fix,
            can_auto_fix=True,
        )


def build_physical_checks() -> list[BaseCheck]:
    return [
        CPUUsageCheck(),
        MemoryUsageCheck(),
        DiskUsageCheck(),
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
