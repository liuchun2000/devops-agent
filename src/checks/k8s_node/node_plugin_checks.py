from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Any

from src.checks.base import BaseCheck
from src.checks.physical.helpers import (
    collection_error,
    read_only_result,
    summary_with_notes,
    worse_status,
)
from src.core.models import (
    CheckResult,
    CheckStatus,
    ExecutionContext,
    SystemInfo,
)

INCOMPLETE_FACTS = "incomplete_node_plugin_facts"


def _plugin_group(system_info: SystemInfo, key: str) -> dict[str, Any]:
    plugins = (
        system_info.node_plugins if isinstance(system_info.node_plugins, dict) else {}
    )
    value = plugins.get(key)
    return value if isinstance(value, dict) else {}


def _same_cidr(left: str, right: str) -> bool | None:
    try:
        return ipaddress.ip_network(left.strip(), strict=False) == ipaddress.ip_network(
            right.strip(), strict=False
        )
    except ValueError:
        return None


def _normalize_socket(path: str) -> str:
    value = path.strip()
    if value.startswith("unix://"):
        value = value[len("unix://") :]
    if value.startswith("/var/run/"):
        value = "/run/" + value[len("/var/run/") :]
    return value


@dataclass(slots=True)
class CNIPluginConfigCheck(BaseCheck):
    """CNI 插件、二进制、kubelet networkPlugin 与集群 Pod CIDR 的协同一致性。"""

    check_id: str = "k8s.cni_plugin_config"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "CNI 插件配置一致性检查"
        effect = "确认 CNI 插件、二进制、kubelet 网络插件与集群 Pod CIDR 协同一致"
        error = collection_error(system_info, "cni") or collection_error(
            system_info, "kubelet"
        )
        cni = _plugin_group(system_info, "cni")
        kubelet = _plugin_group(system_info, "kubelet")
        plugin = str(cni.get("plugin") or "")
        binaries = cni.get("binaries") if isinstance(cni.get("binaries"), dict) else {}
        network_plugin = str(kubelet.get("network_plugin") or "")
        cni_pod_cidr = str(cni.get("pod_cidr") or "")
        cluster_pod_cidr = str((context.cluster_facts or {}).get("pod_cidr") or "")
        missing_binaries: list[str] = []
        for binary_name in (plugin, "loopback"):
            if binary_name and binaries.get(binary_name) is False:
                missing_binaries.append(binary_name)
        details: dict[str, Any] = {
            "cni_config_file": cni.get("config_file"),
            "cni_plugin": plugin,
            "kubelet_network_plugin": network_plugin,
            "binaries": binaries,
            "missing_binaries": missing_binaries,
            "cni_pod_cidr": cni_pod_cidr,
            "cluster_pod_cidr": cluster_pod_cidr,
            "pod_cidr_check": "unknown",
        }
        if error:
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, f"采集失败（{error}）"),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if not plugin:
            details["pod_cidr_check"] = "cni_plugin_unavailable"
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "未读取到 CNI 插件名称，无法判定"),
                CheckStatus.ERROR,
                details,
                error="cni_plugin_unavailable",
            )
        status = CheckStatus.PASS
        problems: list[str] = []
        # 新版 kubelet 已移除 networkPlugin 配置项（默认即 CNI）；仅当显式配置为其它值时视为不一致。
        if network_plugin and network_plugin.lower() != "cni":
            status = worse_status(status, CheckStatus.FAIL)
            problems.append(
                f"kubelet networkPlugin={network_plugin} 与 CNI 插件 {plugin} 不一致（期望 cni）"
            )
        if missing_binaries:
            status = worse_status(status, CheckStatus.FAIL)
            problems.append(f"缺少 CNI 二进制: {', '.join(missing_binaries)}")
        if cluster_pod_cidr and cni_pod_cidr:
            same = _same_cidr(cluster_pod_cidr, cni_pod_cidr)
            if same is None:
                details["pod_cidr_check"] = "invalid_cidr"
            elif same:
                details["pod_cidr_check"] = "match"
            else:
                details["pod_cidr_check"] = "mismatch"
                status = worse_status(status, CheckStatus.WARN)
                problems.append(
                    f"CNI Pod CIDR {cni_pod_cidr} 与集群 Pod CIDR {cluster_pod_cidr} 不一致"
                )
        elif cluster_pod_cidr and not cni_pod_cidr:
            details["pod_cidr_check"] = "cni_pod_cidr_missing"
        else:
            # 单机检查或控制面未采到 pod_cidr 时，只标 unknown，不猜测一致性。
            details["pod_cidr_check"] = "cluster_pod_cidr_unavailable"
        notes = "；".join(problems) if problems else None
        return read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            status,
            details,
        )


@dataclass(slots=True)
class CRISystemdCgroupCheck(BaseCheck):
    """CRI 与 kubelet 的 cgroup driver 需同时使用 systemd。"""

    check_id: str = "k8s.cri_systemd_cgroup"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "CRI 与 kubelet cgroup 驱动一致性检查"
        effect = "确认 containerd/crio 的 SystemdCgroup 与 kubelet cgroupDriver 均为 systemd"
        error = collection_error(system_info, "cri") or collection_error(
            system_info, "kubelet"
        )
        cri = _plugin_group(system_info, "cri")
        kubelet = _plugin_group(system_info, "kubelet")
        cri_systemd = cri.get("systemd_cgroup")
        kubelet_driver = str(kubelet.get("cgroup_driver") or "")
        details: dict[str, Any] = {
            "cri_runtime": cri.get("runtime"),
            "cri_systemd_cgroup": cri_systemd,
            "kubelet_cgroup_driver": kubelet_driver,
            "expected_kubelet_cgroup_driver": "systemd",
        }
        if error:
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, f"采集失败（{error}）"),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if not isinstance(cri_systemd, bool) or not kubelet_driver:
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, "CRI 或 kubelet 的 cgroup 配置不完整，无法判定"),
                CheckStatus.ERROR,
                details,
                error=INCOMPLETE_FACTS,
            )
        if cri_systemd and kubelet_driver.lower() == "systemd":
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect),
                CheckStatus.PASS,
                details,
            )
        notes = (
            f"CRI SystemdCgroup={cri_systemd}，kubelet cgroupDriver={kubelet_driver}，"
            "两侧需同时为 systemd，修改后需重启对应组件"
        )
        return read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            CheckStatus.FAIL,
            details,
        )


@dataclass(slots=True)
class CRISandboxImageCheck(BaseCheck):
    check_id: str = "k8s.cri_sandbox_image"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "CRI sandbox 镜像一致性检查"
        effect = "确认 CRI sandbox_image 与 kubelet pause 镜像一致，避免 Pod 启动拉镜像失败"
        error = collection_error(system_info, "cri") or collection_error(
            system_info, "kubelet"
        )
        cri = _plugin_group(system_info, "cri")
        kubelet = _plugin_group(system_info, "kubelet")
        sandbox_image = str(cri.get("sandbox_image") or "").strip()
        pause_image = str(kubelet.get("pause_image") or "").strip()
        details: dict[str, Any] = {
            "cri_runtime": cri.get("runtime"),
            "cri_sandbox_image": sandbox_image,
            "kubelet_pause_image": pause_image,
        }
        if error:
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, f"采集失败（{error}）"),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if not sandbox_image or not pause_image:
            missing = [
                label
                for label, value in (
                    ("cri.sandbox_image", sandbox_image),
                    ("kubelet.pause_image", pause_image),
                )
                if not value
            ]
            details["missing_fields"] = missing
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(
                    name, effect, f"缺少对比字段: {', '.join(missing)}"
                ),
                CheckStatus.ERROR,
                details,
                error=INCOMPLETE_FACTS,
            )
        if sandbox_image == pause_image:
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect),
                CheckStatus.PASS,
                details,
            )
        notes = (
            f"CRI sandbox_image={sandbox_image} 与 kubelet pause_image={pause_image} 不一致，"
            "可能导致节点无法创建 sandbox"
        )
        return read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            CheckStatus.FAIL,
            details,
        )


@dataclass(slots=True)
class KubeletRuntimeSocketCheck(BaseCheck):
    check_id: str = "k8s.kubelet_runtime_socket"

    def run(self, context: ExecutionContext, system_info: SystemInfo) -> CheckResult:
        name = "kubelet runtime socket 一致性检查"
        effect = "确认 kubelet 配置的 runtime endpoint 与 CRI socket 路径一致"
        error = collection_error(system_info, "cri") or collection_error(
            system_info, "kubelet"
        )
        cri = _plugin_group(system_info, "cri")
        kubelet = _plugin_group(system_info, "kubelet")
        endpoint = str(kubelet.get("runtime_endpoint") or "").strip()
        socket_path = str(cri.get("socket_path") or "").strip()
        details: dict[str, Any] = {
            "cri_runtime": cri.get("runtime"),
            "kubelet_runtime_endpoint": endpoint,
            "cri_socket_path": socket_path,
        }
        if error:
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect, f"采集失败（{error}）"),
                CheckStatus.ERROR,
                details,
                error=error,
            )
        if not endpoint or not socket_path:
            missing = [
                label
                for label, value in (
                    ("kubelet.runtime_endpoint", endpoint),
                    ("cri.socket_path", socket_path),
                )
                if not value
            ]
            details["missing_fields"] = missing
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(
                    name, effect, f"缺少对比字段: {', '.join(missing)}"
                ),
                CheckStatus.ERROR,
                details,
                error=INCOMPLETE_FACTS,
            )
        details["normalized_kubelet_endpoint"] = _normalize_socket(endpoint)
        details["normalized_cri_socket"] = _normalize_socket(socket_path)
        if _normalize_socket(endpoint) == _normalize_socket(socket_path):
            return read_only_result(
                context,
                system_info,
                self.check_id,
                summary_with_notes(name, effect),
                CheckStatus.PASS,
                details,
            )
        notes = (
            f"kubelet runtime endpoint={endpoint} 与 CRI socket={socket_path} 不一致"
        )
        return read_only_result(
            context,
            system_info,
            self.check_id,
            summary_with_notes(name, effect, notes),
            CheckStatus.FAIL,
            details,
        )


def build_node_plugin_checks() -> list[BaseCheck]:
    return [
        CNIPluginConfigCheck(),
        CRISystemdCgroupCheck(),
        CRISandboxImageCheck(),
        KubeletRuntimeSocketCheck(),
    ]
