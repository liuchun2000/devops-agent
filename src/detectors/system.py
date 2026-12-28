from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any, Callable

from src.core.exceptions import ConfigurationError, ExecutionError, UnsupportedOSError
from src.core.models import ExecutionContext, ExecutionMode, SystemInfo, TargetRole
from src.detectors.os_profile import normalize_os_profile
from src.executors.base import BaseExecutor

DEFAULT_COLLECTION_SCRIPT = (
    Path(__file__).resolve().parent.parent / "shell/collect_system_info.sh"
)


class SystemDetector:
    def __init__(self, script_path: Path) -> None:
        self.script_path = script_path

    def detect(self, context: ExecutionContext, executor: BaseExecutor) -> SystemInfo:
        command = self._build_collection_command(context)
        result = executor.run(command, timeout=30)
        if result.return_code != 0:
            stderr = result.stderr.strip()
            stdout = result.stdout.strip()
            raise ExecutionError(
                f"系统信息采集失败: return_code={result.return_code}, stderr={stderr}, stdout={stdout}"
            )

        try:
            payload = self._extract_json_payload(result.stdout)
        except json.JSONDecodeError as exc:
            raise ExecutionError(
                f"系统信息输出不是合法 JSON: stdout={result.stdout.strip()}"
            ) from exc

        os_type = _string_field(payload, "os_type", "unknown")
        if os_type.lower() != "linux":
            raise UnsupportedOSError(f"暂不支持的操作系统: {os_type}")

        errors = _dict_field(payload, "collection_errors", {})
        config_values = _dict_field(payload, "config_values", errors)
        os_profile = _build_os_profile(payload, config_values, errors)
        partitions = _list_field(payload, "partitions", errors)
        node_plugins = _optional_dict_field(payload, "node_plugins", errors)
        gpu = _optional_dict_field(payload, "gpu", errors)
        network_link = _optional_dict_field(payload, "network_link", errors)
        network_bandwidth = _optional_dict_field(payload, "network_bandwidth", errors)
        hardware = _optional_dict_field(payload, "hardware", errors)
        tools = _optional_dict_field(payload, "tools", errors)
        role_value = payload.get("target_role")
        if role_value not in {role.value for role in TargetRole}:
            errors.setdefault("target_role", "invalid_target_role")
            role_value = context.target.role.value

        return SystemInfo(
            hostname=_string_field(payload, "hostname", "unknown", errors),
            os_type=os_type,
            os_version=_string_field(payload, "os_version", "unknown", errors),
            kernel_version=_string_field(payload, "kernel_version", "unknown", errors),
            virtualization_type=_string_field(
                payload, "virtualization_type", "unknown", errors
            ),
            target_role=role_value,
            cpu_usage_percent=_number_field(
                payload, "cpu_usage_percent", float, 0.0, errors
            ),
            memory_usage_percent=_number_field(
                payload, "memory_usage_percent", float, 0.0, errors
            ),
            disk_usage_percent=_number_field(
                payload, "disk_usage_percent", float, 0.0, errors
            ),
            network_default_interface=_string_field(
                payload, "network_default_interface", "", errors
            ),
            network_rx_bytes=_number_field(
                payload, "network_rx_bytes", int, 0, errors
            ),
            network_tx_bytes=_number_field(
                payload, "network_tx_bytes", int, 0, errors
            ),
            sysctl=_dict_field(payload, "sysctl", errors),
            config_values=config_values,
            vm_insights=_dict_field(payload, "vm_insights", errors),
            os_profile=os_profile,
            partitions=partitions,
            node_plugins=node_plugins,
            gpu=gpu,
            network_link=network_link,
            network_bandwidth=network_bandwidth,
            hardware=hardware,
            tools={key: bool(value) for key, value in tools.items()},
            collection_errors=errors,
        )

    def _build_collection_command(self, context: ExecutionContext) -> str:
        role = shlex.quote(context.target.role.value)
        if context.target.mode == ExecutionMode.LOCAL:
            return f"DEVOPS_TARGET_ROLE={role} bash {shlex.quote(str(self.script_path))}"
        return build_remote_collection_command(context.target.role, self.script_path)

    def _extract_json_payload(self, raw_output: str) -> dict[str, object]:
        """从可能混有 SSH 交互提示的输出中提取 JSON 结果。"""
        text = raw_output.strip()
        if not text:
            raise json.JSONDecodeError("empty output", raw_output, 0)

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start == -1 or end == -1 or end < start:
                raise
            return json.loads(text[start : end + 1])


def build_remote_collection_command(
    target_role: TargetRole = TargetRole.PHYSICAL,
    script_path: Path | None = None,
) -> str:
    """SSH 模式以内联 heredoc 执行本地采集脚本，避免向远端写入临时文件。"""
    path = script_path or DEFAULT_COLLECTION_SCRIPT
    if not path.exists():
        raise ConfigurationError(f"采集脚本不存在: {path}")
    script_body = path.read_text(encoding="utf-8").rstrip()
    return (
        f'DEVOPS_TARGET_ROLE="{target_role.value}" bash <<"__DEVOPS_AGENT_REMOTE__"\n'
        f"{script_body}\n"
        "__DEVOPS_AGENT_REMOTE__"
    )


def _string_field(
    payload: dict[str, object],
    key: str,
    default: str,
    errors: dict[str, str] | None = None,
) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        if errors is not None:
            errors.setdefault(key, "missing_field")
        return default
    return value


def _number_field(
    payload: dict[str, object],
    key: str,
    converter: Callable[[Any], Any],
    default: Any,
    errors: dict[str, str],
) -> Any:
    raw = payload.get(key)
    if raw is None or raw == "":
        errors.setdefault(key, "missing_field")
        return default
    try:
        return converter(raw)
    except (TypeError, ValueError):
        errors.setdefault(key, "invalid_value")
        return default


def _dict_field(
    payload: dict[str, object],
    key: str,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    value = payload.get(key)
    if isinstance(value, dict):
        return value
    if errors is not None:
        errors.setdefault(key, "invalid_value")
    return {}


def _optional_dict_field(
    payload: dict[str, object], key: str, errors: dict[str, str]
) -> dict[str, Any]:
    """阶段 3 追加字段：缺字段按空处理以兼容旧输出，类型错误才记录采集错误。"""
    value = payload.get(key)
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    errors.setdefault(key, "invalid_value")
    return {}


def _build_os_profile(
    payload: dict[str, object],
    config_values: dict[str, Any],
    errors: dict[str, str],
) -> dict[str, Any]:
    raw_profile = payload.get("os_profile")
    if isinstance(raw_profile, dict) and raw_profile:
        if raw_profile.get("supported") is False:
            errors.setdefault("os_profile", "unsupported_os")
        return raw_profile
    if "os_release_id" not in config_values and "os_release_version_id" not in config_values:
        return {}
    profile = normalize_os_profile(
        {
            "ID": str(config_values.get("os_release_id") or ""),
            "VERSION_ID": str(config_values.get("os_release_version_id") or ""),
            "ID_LIKE": str(config_values.get("os_release_id_like") or ""),
        }
    )
    if not profile["supported"]:
        errors.setdefault("os_profile", "unsupported_os")
    return profile


def _list_field(
    payload: dict[str, object], key: str, errors: dict[str, str]
) -> list[dict[str, Any]]:
    value = payload.get(key)
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if value is not None:
        errors.setdefault(key, "invalid_value")
    return []


def classify_environment(system_info: SystemInfo) -> str:
    virtualization = system_info.virtualization_type.strip().lower()
    if virtualization in {"", "physical", "none", "unknown"}:
        return "physical"
    return "vm"
