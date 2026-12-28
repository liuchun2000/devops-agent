from __future__ import annotations

from typing import Any

from src.core.exceptions import ConfigurationError
from src.core.models import ExecutionContext

# 默认阈值来自 docs/k8s-cluster-check-design.md 第 2 节；配置缺失时规则层回落到这里，
# 并在 details.thresholds 中输出实际生效值，便于现场核对。
DEFAULT_THRESHOLDS: dict[str, dict[str, float]] = {
    "disk_usage_percent": {"warn": 85.0, "fail": 90.0},
    "bandwidth_usage_percent": {"warn": 80.0, "fail": 90.0},
    "gpu_temperature_celsius": {"warn": 80.0, "fail": 90.0},
    "gpu_memory_usage_percent": {"warn": 90.0, "fail": 95.0},
    "etcd_db_usage_percent": {"warn": 80.0, "fail": 90.0},
    "hdd_temperature_celsius": {"warn": 45.0, "fail": 55.0},
}


def resolve_thresholds(overrides: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    """合并默认阈值与用户配置，异常配置直接报错而不是静默回落到默认值。"""
    resolved = {key: dict(value) for key, value in DEFAULT_THRESHOLDS.items()}
    if overrides is None:
        return resolved
    if not isinstance(overrides, dict):
        raise ConfigurationError("thresholds 配置必须是 JSON 对象")
    for key, value in overrides.items():
        if key not in resolved:
            raise ConfigurationError(f"不支持的阈值配置项: {key}")
        if not isinstance(value, dict):
            raise ConfigurationError(f"阈值配置项必须是对象: {key}")
        for field_name in ("warn", "fail"):
            if field_name not in value:
                raise ConfigurationError(f"阈值配置缺少 {field_name}: {key}")
            try:
                resolved[key][field_name] = float(value[field_name])
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(
                    f"阈值配置不是数字: {key}.{field_name}"
                ) from exc
        if resolved[key]["warn"] >= resolved[key]["fail"]:
            raise ConfigurationError(f"阈值配置 warn 必须小于 fail: {key}")
    return resolved


def threshold_value(
    context: ExecutionContext, key: str, field_name: str, default: float
) -> float:
    """读取规则实际生效阈值；上下文未注入配置时回落到规则类默认值。"""
    configured = context.thresholds.get(key) if context.thresholds else None
    if isinstance(configured, dict) and field_name in configured:
        try:
            return float(configured[field_name])
        except (TypeError, ValueError):
            pass
    return default
