from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.checks.base import BaseCheck
from src.checks.physical.helpers import (
    collection_error,
    read_only_result as _read_only_result,
    summary_with_notes,
    to_number as _number,
    worse_status as _worse,
)
from src.checks.thresholds import threshold_value
from src.checks.tool_whitelist import build_tool_confirmation, tool_missing_hint
from src.core.models import (
    CheckResult,
    CheckStatus,
    ExecutionContext,
    SystemInfo,
)


@dataclass(slots=True)
class GPUHealthCheck(BaseCheck):
    """GPU 温度、显存与 ECC 判定；无 GPU 时明确标记未检测而不是报错。"""

    check_id: str = "resource.gpu_health"
    temp_warn: float = 80.0
    temp_fail: float = 90.0
    memory_warn: float = 90.0
    memory_fail: float = 95.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "GPU 健康检查"
        effect = "识别 GPU 温度、显存与 ECC 错误异常，避免计算任务中断"
        temp_warn = threshold_value(
            context, "gpu_temperature_celsius", "warn", self.temp_warn
        )
        temp_fail = threshold_value(
            context, "gpu_temperature_celsius", "fail", self.temp_fail
        )
        memory_warn = threshold_value(
            context, "gpu_memory_usage_percent", "warn", self.memory_warn
        )
        memory_fail = threshold_value(
            context, "gpu_memory_usage_percent", "fail", self.memory_fail
        )
        confirmation = build_tool_confirmation(
            context, system_info, ("nvidia-smi", "rocm-smi")
        )
        error = collection_error(system_info, "gpu")
        gpu = system_info.gpu if isinstance(system_info.gpu, dict) else {}
        present = bool(gpu.get("present"))
        details: dict[str, Any] = {
            "thresholds": {
                "temperature_celsius": {"warn": temp_warn, "fail": temp_fail},
                "memory_usage_percent": {"warn": memory_warn, "fail": memory_fail},
            },
            "gpu_present": present,
            "vendor": gpu.get("vendor"),
            "driver_version": gpu.get("driver_version"),
            "devices": gpu.get("devices") or [],
            "abnormal_devices": [],
        }
        if confirmation["missing_tools"]:
            details["tool_confirmation"] = confirmation
        if error:
            hint = tool_missing_hint(confirmation)
            reason = f"采集失败（{error}）"
            if hint:
                reason = f"{reason}，{hint}"
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, reason),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if not present:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "未检测到 GPU，跳过判定"),
                CheckStatus.PASS,
                details,
            )
        devices = details["devices"]
        if not devices:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "检测到 GPU 但未采集到指标，无法判定"),
                CheckStatus.ERROR,
                details,
                error="gpu_metrics_unavailable",
            )
        worst = CheckStatus.PASS
        abnormal: list[dict[str, Any]] = []
        for device in devices:
            status = CheckStatus.PASS
            reasons: list[str] = []
            temperature = _number(device.get("temperature_celsius"))
            if temperature is not None:
                if temperature >= temp_fail:
                    status = _worse(status, CheckStatus.FAIL)
                    reasons.append(f"温度 {temperature}℃ >= {temp_fail}℃")
                elif temperature >= temp_warn:
                    status = _worse(status, CheckStatus.WARN)
                    reasons.append(f"温度 {temperature}℃ >= {temp_warn}℃")
            memory_usage = _number(device.get("memory_usage_percent"))
            if memory_usage is not None:
                if memory_usage >= memory_fail:
                    status = _worse(status, CheckStatus.FAIL)
                    reasons.append(f"显存使用率 {memory_usage}% >= {memory_fail}%")
                elif memory_usage >= memory_warn:
                    status = _worse(status, CheckStatus.WARN)
                    reasons.append(f"显存使用率 {memory_usage}% >= {memory_warn}%")
            ecc_errors = _number(device.get("ecc_uncorrected"))
            if ecc_errors is not None and ecc_errors > 0:
                status = _worse(status, CheckStatus.FAIL)
                reasons.append(f"ECC 不可纠正错误 {ecc_errors} > 0")
            if status != CheckStatus.PASS:
                abnormal.append(
                    {**device, "status": status.value, "reasons": reasons}
                )
                worst = _worse(worst, status)
        details["abnormal_devices"] = abnormal
        notes = (
            f"存在 {len(abnormal)} 个异常 GPU，需人工排查散热、显存或硬件故障"
            if abnormal
            else None
        )
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            worst,
            details,
        )


@dataclass(slots=True)
class NetworkLinkCheck(BaseCheck):
    """网卡链路状态与协商速率判定；ethtool 不可用时输出 unknown 而不是当成正常。"""

    check_id: str = "resource.network_link"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "网卡链路状态检查"
        effect = "识别默认网卡链路未 up、双工异常或协商速率降级，避免吞吐下降"
        error = collection_error(system_info, "network_link")
        link = (
            system_info.network_link if isinstance(system_info.network_link, dict) else {}
        )
        confirmation = build_tool_confirmation(context, system_info, ("ethtool",))
        link_state = link.get("link")
        details: dict[str, Any] = {
            "interface": link.get("interface")
            or system_info.network_default_interface,
            "link": link_state,
            "duplex": link.get("duplex"),
            "speed_mbps": link.get("speed_mbps"),
            "supported_max_mbps": link.get("supported_max_mbps"),
        }
        if confirmation["missing_tools"]:
            details["tool_confirmation"] = confirmation
        if error:
            hint = tool_missing_hint(confirmation)
            reason = f"采集失败（{error}）"
            if hint:
                reason = f"{reason}，{hint}"
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, reason),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if not link or link.get("available") is False:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "未采集到链路信息，无法判定"),
                CheckStatus.ERROR,
                details,
                error="network_link_unavailable",
            )
        if link_state is not True and link_state is not False:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "无法确认链路状态"),
                CheckStatus.ERROR,
                details,
                error="link_state_unknown",
            )
        status = CheckStatus.PASS
        problems: list[str] = []
        if link_state is False:
            status = CheckStatus.FAIL
            problems.append("链路未 up")
        duplex = str(link.get("duplex") or "unknown").lower()
        if duplex == "half":
            status = CheckStatus.FAIL
            problems.append("双工模式为 half")
        speed = _number(link.get("speed_mbps"))
        max_speed = _number(link.get("supported_max_mbps"))
        if speed is not None and max_speed is not None and speed < max_speed:
            status = _worse(status, CheckStatus.WARN)
            problems.append(
                f"协商速率 {speed}Mb/s 低于网卡能力 {max_speed}Mb/s"
            )
        notes = "；".join(problems) if problems else None
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            status,
            details,
        )


@dataclass(slots=True)
class BandwidthUsageCheck(BaseCheck):
    """按网卡能力计算实际吞吐使用率；采样失败或链路速率未知时输出 unknown。"""

    check_id: str = "resource.bandwidth_usage"
    warn_threshold: float = 80.0
    fail_threshold: float = 90.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "网卡带宽使用率检查"
        effect = "识别网卡吞吐是否接近链路能力上限，避免业务流量拥塞"
        warn_threshold = threshold_value(
            context, "bandwidth_usage_percent", "warn", self.warn_threshold
        )
        fail_threshold = threshold_value(
            context, "bandwidth_usage_percent", "fail", self.fail_threshold
        )
        error = collection_error(system_info, "network_bandwidth")
        facts = (
            system_info.network_bandwidth
            if isinstance(system_info.network_bandwidth, dict)
            else {}
        )
        utilization = _number(facts.get("utilization_percent"))
        details: dict[str, Any] = {
            "thresholds": {"warn": warn_threshold, "fail": fail_threshold},
            "interface": facts.get("interface")
            or system_info.network_default_interface,
            "rx_rate_mbps": facts.get("rx_rate_mbps"),
            "tx_rate_mbps": facts.get("tx_rate_mbps"),
            "link_speed_mbps": facts.get("link_speed_mbps"),
            "utilization_percent": facts.get("utilization_percent"),
            "interval_seconds": facts.get("interval_seconds"),
        }
        if error:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, f"采集失败（{error}）"),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if utilization is None:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "链路速率未知，无法计算带宽使用率"),
                CheckStatus.ERROR,
                details,
                error="link_speed_unavailable",
            )
        if utilization >= fail_threshold:
            status = CheckStatus.FAIL
        elif utilization >= warn_threshold:
            status = CheckStatus.WARN
        else:
            status = CheckStatus.PASS
        notes = (
            f"当前带宽使用率 {utilization}%（阈值 {warn_threshold}%/{fail_threshold}%）"
            if status != CheckStatus.PASS
            else None
        )
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            status,
            details,
        )


def build_extended_checks() -> list[BaseCheck]:
    return [GPUHealthCheck(), NetworkLinkCheck(), BandwidthUsageCheck()]
