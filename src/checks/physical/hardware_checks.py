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


def _group(system_info: SystemInfo, key: str) -> dict[str, Any]:
    hardware = (
        system_info.hardware if isinstance(system_info.hardware, dict) else {}
    )
    value = hardware.get(key)
    return value if isinstance(value, dict) else {}


def _hardware_error_result(
    context: ExecutionContext,
    system_info: SystemInfo,
    check_id: str,
    name: str,
    effect: str,
    details: dict[str, Any],
    required_tools: tuple[str, ...],
    error: str,
) -> CheckResult:
    confirmation = build_tool_confirmation(context, system_info, required_tools)
    if confirmation["missing_tools"]:
        details["tool_confirmation"] = confirmation
    hint = tool_missing_hint(confirmation)
    reason = f"采集失败（{error}）"
    if hint:
        reason = f"{reason}，{hint}"
    return _read_only_result(
        context,
        system_info,
        check_id,
        summary_with_notes(name, effect, reason),
        CheckStatus.ERROR,
        details,
        error=error,
    )


@dataclass(slots=True)
class HardwareInventoryCheck(BaseCheck):
    check_id: str = "hardware.inventory"
    required_tools: tuple[str, ...] = ("dmidecode",)

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "硬件资产信息检查"
        effect = "记录厂商、型号与 BIOS 版本，供资产核对与故障定位"
        error = collection_error(system_info, "hardware.inventory")
        inventory = _group(system_info, "inventory")
        details: dict[str, Any] = {"inventory": inventory}
        if error:
            return _hardware_error_result(
                context,
                system_info,
                self.check_id,
                name,
                effect,
                details,
                self.required_tools,
                error,
            )
        notes = (
            f"{inventory.get('manufacturer') or 'unknown'} "
            f"{inventory.get('product_name') or 'unknown'}，"
            f"BIOS {inventory.get('bios_version') or 'unknown'}"
        )
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            CheckStatus.PASS,
            details,
        )


@dataclass(slots=True)
class HardwareSmartCheck(BaseCheck):
    check_id: str = "hardware.smart"
    required_tools: tuple[str, ...] = ("smartctl",)
    temp_warn: float = 45.0
    temp_fail: float = 55.0

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "磁盘 SMART 健康检查"
        effect = "识别磁盘健康异常、坏道增长与温度过高，提前更换故障盘"
        temp_warn = threshold_value(
            context, "hdd_temperature_celsius", "warn", self.temp_warn
        )
        temp_fail = threshold_value(
            context, "hdd_temperature_celsius", "fail", self.temp_fail
        )
        error = collection_error(system_info, "hardware.storage_smart")
        smart = _group(system_info, "storage_smart")
        disks = smart.get("disks") or []
        details: dict[str, Any] = {
            "thresholds": {"temperature_celsius": {"warn": temp_warn, "fail": temp_fail}},
            "disks": disks,
            "abnormal_disks": [],
        }
        if error:
            return _hardware_error_result(
                context,
                system_info,
                self.check_id,
                name,
                effect,
                details,
                self.required_tools,
                error,
            )
        if not disks:
            return _read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "未发现可检查的物理磁盘"),
                CheckStatus.ERROR,
                details,
                error="no_disks",
            )
        worst = CheckStatus.PASS
        abnormal: list[dict[str, Any]] = []
        for disk in disks:
            status = CheckStatus.PASS
            reasons: list[str] = []
            if str(disk.get("health") or "").lower() == "failed":
                status = _worse(status, CheckStatus.FAIL)
                reasons.append("SMART 健康状态为 FAILED")
            reallocated = _number(disk.get("reallocated_sectors"))
            if reallocated is not None and reallocated > 0:
                status = _worse(status, CheckStatus.FAIL)
                reasons.append(f"重映射扇区数 {reallocated} > 0")
            media_errors = _number(disk.get("media_errors"))
            if media_errors is not None and media_errors > 0:
                status = _worse(status, CheckStatus.FAIL)
                reasons.append(f"介质数据完整性错误 {media_errors} > 0")
            temperature = _number(disk.get("temperature_celsius"))
            if temperature is not None:
                if temperature >= temp_fail:
                    status = _worse(status, CheckStatus.FAIL)
                    reasons.append(f"温度 {temperature}℃ >= {temp_fail}℃")
                elif temperature >= temp_warn:
                    status = _worse(status, CheckStatus.WARN)
                    reasons.append(f"温度 {temperature}℃ >= {temp_warn}℃")
            if status != CheckStatus.PASS:
                abnormal.append({**disk, "status": status.value, "reasons": reasons})
                worst = _worse(worst, status)
        details["abnormal_disks"] = abnormal
        notes = (
            f"存在 {len(abnormal)} 块异常磁盘，建议检查并更换故障盘" if abnormal else None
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
class HardwareMemoryEccCheck(BaseCheck):
    check_id: str = "hardware.memory_ecc"
    required_tools: tuple[str, ...] = ()

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "内存 ECC 错误检查"
        effect = "识别内存可纠正与不可纠正错误，避免静默数据损坏或宕机"
        error = collection_error(system_info, "hardware.memory_ecc")
        ecc = _group(system_info, "memory_ecc")
        details: dict[str, Any] = {
            "corrected_total": ecc.get("corrected_total"),
            "uncorrected_total": ecc.get("uncorrected_total"),
        }
        if error:
            return _hardware_error_result(
                context,
                system_info,
                self.check_id,
                name,
                effect,
                details,
                self.required_tools,
                error,
            )
        corrected = _number(ecc.get("corrected_total")) or 0.0
        uncorrected = _number(ecc.get("uncorrected_total")) or 0.0
        if uncorrected > 0:
            status = CheckStatus.FAIL
            notes = f"存在 {int(uncorrected)} 次不可纠正错误，建议检查内存条"
        elif corrected > 0:
            status = CheckStatus.WARN
            notes = f"存在 {int(corrected)} 次可纠正错误，建议持续观察是否增长"
        else:
            status = CheckStatus.PASS
            notes = None
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            status,
            details,
        )


@dataclass(slots=True)
class HardwareCpuMceCheck(BaseCheck):
    check_id: str = "hardware.cpu_mce"
    required_tools: tuple[str, ...] = ()

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "CPU 机器检查异常检查"
        effect = "识别 CPU MCE 记录，提前发现处理器或平台硬件故障"
        error = collection_error(system_info, "hardware.cpu_mce")
        mce = _group(system_info, "cpu_mce")
        details: dict[str, Any] = {
            "corrected_errors": mce.get("corrected_errors"),
            "dmesg_mce_events": mce.get("dmesg_mce_events"),
        }
        if error:
            return _hardware_error_result(
                context,
                system_info,
                self.check_id,
                name,
                effect,
                details,
                self.required_tools,
                error,
            )
        corrected = _number(mce.get("corrected_errors")) or 0.0
        dmesg_events = _number(mce.get("dmesg_mce_events")) or 0.0
        if corrected > 0 or dmesg_events > 0:
            status = CheckStatus.WARN
            notes = (
                f"sysfs corrected_error={int(corrected)}，"
                f"dmesg MCE 记录={int(dmesg_events)}，建议检查硬件日志"
            )
        else:
            status = CheckStatus.PASS
            notes = None
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            status,
            details,
        )


@dataclass(slots=True)
class HardwareIpmiCheck(BaseCheck):
    check_id: str = "hardware.ipmi"
    required_tools: tuple[str, ...] = ("ipmitool",)

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "IPMI 传感器检查"
        effect = "识别温度、风扇、电源等带外传感器异常，提前发现硬件隐患"
        error = collection_error(system_info, "hardware.ipmi")
        ipmi = _group(system_info, "ipmi")
        details: dict[str, Any] = {
            "sensors_total": ipmi.get("sensors_total"),
            "abnormal_count": ipmi.get("abnormal_count"),
            "abnormal_sensors": ipmi.get("abnormal_sensors") or [],
        }
        if error:
            return _hardware_error_result(
                context,
                system_info,
                self.check_id,
                name,
                effect,
                details,
                self.required_tools,
                error,
            )
        abnormal_count = int(_number(ipmi.get("abnormal_count")) or 0)
        if abnormal_count > 0:
            status = CheckStatus.FAIL
            notes = f"存在 {abnormal_count} 个非正常传感器，建议检查对应硬件或散热"
        else:
            status = CheckStatus.PASS
            notes = None
        return _read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            status,
            details,
        )


def build_hardware_checks() -> list[BaseCheck]:
    return [
        HardwareInventoryCheck(),
        HardwareSmartCheck(),
        HardwareMemoryEccCheck(),
        HardwareCpuMceCheck(),
        HardwareIpmiCheck(),
    ]
