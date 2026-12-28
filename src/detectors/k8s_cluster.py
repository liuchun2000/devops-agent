from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from src.core.exceptions import ConfigurationError
from src.core.models import (
    ClusterInfo,
    ExecutionMode,
    K8sClusterConfig,
)
from src.executors.base import BaseExecutor
from src.executors.local import LocalExecutor
from src.executors.ssh import SSHExecutor

DEFAULT_CLUSTER_SCRIPT = (
    Path(__file__).resolve().parent.parent / "shell/collect_k8s_cluster.sh"
)

_BEGIN_MARKER = re.compile(r"^__DEVOPS_CLUSTER_GROUP_BEGIN__\s+(\S+)\s*$")
_END_MARKER = re.compile(r"^__DEVOPS_CLUSTER_GROUP_END__\s+(\S+)\s*$")
_FLAG_PATTERN = re.compile(r"--([a-zA-Z0-9-]+)=(\S+)")
_MAX_EVENT_REASONS = 10


class K8sClusterDetector:
    """采集集群控制面事实，不写规则阈值与修复动作。"""

    def __init__(self, script_path: Path = DEFAULT_CLUSTER_SCRIPT) -> None:
        self.script_path = script_path

    def detect(
        self,
        config: K8sClusterConfig,
        executor: BaseExecutor | None = None,
    ) -> ClusterInfo:
        entry_mode = resolve_entry_mode(config)
        active_executor = executor or _build_default_executor(config, entry_mode)
        command = self.build_collection_command(config, entry_mode)
        result = active_executor.run(command, timeout=config.api_timeout + 10)
        segments = _parse_segments(result.stdout)
        errors: dict[str, str] = {}
        if result.return_code != 0 and not segments:
            errors["cluster"] = f"collection_failed: return_code={result.return_code}"

        return _build_cluster_info(config, entry_mode, segments, errors)

    def build_collection_command(
        self, config: K8sClusterConfig, entry_mode: str
    ) -> str:
        """以内联 heredoc 执行采集脚本，避免向目标机写入脚本文件。"""
        if not self.script_path.exists():
            raise ConfigurationError(f"集群采集脚本不存在: {self.script_path}")
        script_body = self.script_path.read_text(encoding="utf-8").rstrip()
        env_parts = [
            f"DEVOPS_CLUSTER_ENTRY_MODE={shlex.quote(entry_mode)}",
            f"DEVOPS_API_SERVER={shlex.quote(config.api_server or '')}",
            f"DEVOPS_KUBECONFIG={shlex.quote(config.kubeconfig or '')}",
            f"DEVOPS_API_TOKEN_REF={shlex.quote(config.api_token_ref or '')}",
            f"DEVOPS_API_TIMEOUT={shlex.quote(str(config.api_timeout))}",
        ]
        return (
            " ".join(env_parts)
            + ' bash <<"__DEVOPS_CLUSTER_COLLECT__"\n'
            + f"{script_body}\n"
            + "__DEVOPS_CLUSTER_COLLECT__"
        )


def resolve_entry_mode(config: K8sClusterConfig) -> str:
    """auto 按 master 配置选择入口；显式入口缺少必需配置时立即报错。"""
    mode = config.entry_mode
    if mode == "auto":
        return "master_ssh" if config.master is not None else "direct_api"
    if mode == "master_ssh":
        if config.master is None:
            raise ConfigurationError("master_ssh 入口缺少 master 配置")
        if config.master.mode != ExecutionMode.SSH:
            raise ConfigurationError("master_ssh 入口要求 master.mode=ssh")
        return mode
    if mode == "direct_api":
        if not config.api_server:
            raise ConfigurationError("direct_api 入口缺少 api_server 配置")
        return mode
    raise ConfigurationError(f"不支持的集群入口模式: {mode}")


def _build_default_executor(
    config: K8sClusterConfig, entry_mode: str
) -> BaseExecutor:
    if entry_mode == "master_ssh":
        assert config.master is not None
        return SSHExecutor(config.master)
    return LocalExecutor()


def _parse_segments(raw_output: str) -> dict[str, str]:
    segments: dict[str, list[str]] = {}
    current: str | None = None
    for line in raw_output.splitlines():
        stripped = line.strip()
        begin = _BEGIN_MARKER.match(stripped)
        if begin:
            current = begin.group(1)
            segments.setdefault(current, [])
            continue
        end = _END_MARKER.match(stripped)
        if end:
            current = None
            continue
        if current is not None:
            segments[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in segments.items()}


def _parse_segment_json(text: str) -> Any:
    """从可能混有 SSH 交互提示的段文本中提取 JSON。"""
    trimmed = text.strip()
    try:
        return json.loads(trimmed)
    except json.JSONDecodeError:
        start = trimmed.find("{")
        end = trimmed.rfind("}")
        if start == -1 or end == -1 or end < start:
            raise
        return json.loads(trimmed[start : end + 1])


def _segment_error(text: str, json_expected: bool = True) -> str | None:
    if not text:
        return "empty_segment"
    try:
        payload = _parse_segment_json(text)
    except json.JSONDecodeError:
        return "invalid_segment_json" if json_expected else None
    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        return payload["error"]
    return None


def _record_error(errors: dict[str, str], group: str, detail: str) -> None:
    errors.setdefault(group, detail)


def _build_cluster_info(
    config: K8sClusterConfig,
    entry_mode: str,
    segments: dict[str, str],
    errors: dict[str, str],
) -> ClusterInfo:
    api_status = _parse_api_status(segments, errors)
    nodes = _parse_nodes(segments, errors)
    control_plane, manifests = _parse_control_plane(segments, entry_mode, errors)
    etcd = _parse_etcd(segments, manifests, entry_mode, errors)
    workloads = _parse_workloads(segments, errors)
    events = _parse_events(segments, errors)
    certificates = _parse_certificates(segments, entry_mode, errors)
    networking = _parse_networking(segments, nodes, manifests, errors)

    if entry_mode == "master_ssh":
        environment_type = _classify_virtualization(
            segments.get("master_env", "")
        )
    else:
        environment_type = "unknown"
        _record_error(errors, "environment_type", "requires_master_ssh")

    return ClusterInfo(
        cluster_name=config.cluster_name,
        entry_mode=entry_mode,
        environment_type=environment_type,
        api_status=api_status,
        nodes=nodes,
        control_plane=control_plane,
        etcd=etcd,
        workloads=workloads,
        events=events,
        certificates=certificates,
        networking=networking,
        collection_errors=errors,
    )


def _classify_virtualization(value: str) -> str:
    """与 classify_environment 一致的虚拟化事实归类。"""
    normalized = value.strip().lower()
    if normalized in {"", "physical", "none", "unknown"}:
        return "physical"
    return "vm"


def _parse_api_status(
    segments: dict[str, str], errors: dict[str, str]
) -> dict[str, Any]:
    for key in ("api_readyz", "api_livez", "api_version"):
        error = _segment_error(segments.get(key, ""), json_expected=key == "api_version")
        if error:
            _record_error(errors, "api_status", error)
            return {"ready": False, "live": False, "git_version": None}
    try:
        version = _parse_segment_json(segments.get("api_version", ""))
    except json.JSONDecodeError:
        _record_error(errors, "api_status", "invalid_version_json")
        return {"ready": False, "live": False, "git_version": None}
    git_version = version.get("gitVersion") if isinstance(version, dict) else None
    return {
        "ready": bool(segments.get("api_readyz", "").strip()),
        "live": bool(segments.get("api_livez", "").strip()),
        "git_version": git_version,
    }


def _parse_nodes(
    segments: dict[str, str], errors: dict[str, str]
) -> list[dict[str, Any]]:
    text = segments.get("nodes", "")
    error = _segment_error(text)
    if error:
        _record_error(errors, "nodes", error)
        return []
    try:
        payload = _parse_segment_json(text)
    except json.JSONDecodeError:
        _record_error(errors, "nodes", "invalid_nodes_json")
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        _record_error(errors, "nodes", "missing_field: items")
        return []
    nodes: list[dict[str, Any]] = []
    for item in payload["items"]:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        node_info = status.get("nodeInfo") or {}
        conditions = status.get("conditions") or []
        addresses = status.get("addresses") or []
        internal_ip = next(
            (
                addr.get("address")
                for addr in addresses
                if isinstance(addr, dict) and addr.get("type") == "InternalIP"
            ),
            None,
        )
        ready = any(
            isinstance(cond, dict)
            and cond.get("type") == "Ready"
            and cond.get("status") == "True"
            for cond in conditions
        )
        nodes.append(
            {
                "name": metadata.get("name"),
                "internal_ip": internal_ip,
                "ready": ready,
                "kubelet_version": node_info.get("kubeletVersion"),
                "os_image": node_info.get("osImage"),
                "container_runtime_version": node_info.get("containerRuntimeVersion"),
                "pod_cidr": spec.get("podCIDR"),
                "taints": spec.get("taints") or [],
                "unschedulable": bool(spec.get("unschedulable", False)),
                "conditions": conditions,
            }
        )
    return nodes


def _parse_manifests(text: str) -> dict[str, dict[str, str]]:
    """从静态 Pod manifest 文本中提取各组件 --key=value 参数事实。"""
    manifests: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line in text.splitlines():
        header = line.strip()
        if header.startswith("--- "):
            current = header[4:].strip()
            manifests[current] = {}
            continue
        if current is None:
            continue
        for match in _FLAG_PATTERN.finditer(line):
            manifests[current][match.group(1)] = match.group(2)
    return manifests


def _parse_control_plane(
    segments: dict[str, str],
    entry_mode: str,
    errors: dict[str, str],
) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
    leases_error = _segment_error(segments.get("leases", ""))
    if leases_error:
        _record_error(errors, "control_plane.leases", leases_error)
    leases: list[dict[str, Any]] = []
    if not leases_error:
        try:
            payload = _parse_segment_json(segments.get("leases", ""))
            leases = payload.get("items", []) if isinstance(payload, dict) else []
        except json.JSONDecodeError:
            _record_error(errors, "control_plane.leases", "invalid_leases_json")

    def _lease_holder(name: str) -> dict[str, Any] | None:
        for item in leases:
            if isinstance(item, dict) and (item.get("metadata") or {}).get("name") == name:
                spec = item.get("spec") or {}
                return {
                    "holder_identity": spec.get("holderIdentity"),
                    "renew_time": spec.get("renewTime"),
                    "lease_transitions": spec.get("leaseTransitions"),
                }
        return None

    manifests: dict[str, dict[str, str]] = {}
    if entry_mode == "master_ssh":
        manifest_error = _segment_error(
            segments.get("manifests", ""), json_expected=False
        )
        if manifest_error:
            _record_error(errors, "control_plane.manifests", manifest_error)
        else:
            manifests = _parse_manifests(segments.get("manifests", ""))
    else:
        _record_error(errors, "control_plane.manifests", "requires_master_ssh")

    def _flags(component: str) -> dict[str, str]:
        for name, flags in manifests.items():
            if component in name:
                return flags
        return {}

    return (
        {
            "scheduler_lease": _lease_holder("kube-scheduler"),
            "controller_manager_lease": _lease_holder("kube-controller-manager"),
            "apiserver_flags": _flags("apiserver"),
            "controller_manager_flags": _flags("controller-manager"),
            "scheduler_flags": _flags("scheduler"),
            "etcd_flags": _flags("etcd"),
        },
        manifests,
    )


def _parse_etcd(
    segments: dict[str, str],
    manifests: dict[str, dict[str, str]],
    entry_mode: str,
    errors: dict[str, str],
) -> dict[str, Any]:
    status_error = _segment_error(segments.get("etcd_status", ""))
    health_error = _segment_error(segments.get("etcd_health", ""))
    etcd_flags: dict[str, str] = {}
    for flags in manifests.values():
        if "initial-cluster" in flags or "data-dir" in flags:
            etcd_flags = flags
            break

    if status_error and health_error:
        _record_error(
            errors,
            "etcd",
            "requires_master_ssh" if entry_mode != "master_ssh" else status_error,
        )
        return {}

    members: list[str] = []
    healthy_members: list[str] = []
    leader: str | None = None
    db_size: int | None = None
    if not status_error:
        try:
            status_payload = _parse_segment_json(segments.get("etcd_status", ""))
            entries = (
                status_payload if isinstance(status_payload, list) else [status_payload]
            )
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                endpoint = entry.get("Endpoint") or entry.get("endpoint")
                status = entry.get("Status") or {}
                if endpoint:
                    members.append(str(endpoint))
                if status.get("leader") is not None:
                    leader = str(status["leader"])
                if status.get("dbSize") is not None:
                    db_size = int(status["dbSize"])
        except (json.JSONDecodeError, TypeError, ValueError):
            _record_error(errors, "etcd", "invalid_etcd_status_json")
            return {}

    if not health_error:
        try:
            health_payload = _parse_segment_json(segments.get("etcd_health", ""))
            entries = (
                health_payload if isinstance(health_payload, list) else [health_payload]
            )
            for entry in entries:
                if isinstance(entry, dict):
                    endpoint = entry.get("Endpoint") or entry.get("endpoint")
                    if endpoint and entry.get("Health", True):
                        healthy_members.append(str(endpoint))
        except json.JSONDecodeError:
            _record_error(errors, "etcd", "invalid_etcd_health_json")

    if not members and "initial-cluster" in etcd_flags:
        members = [
            member.split("=")[0]
            for member in etcd_flags["initial-cluster"].split(",")
            if member
        ]
    if not healthy_members and members and not health_error:
        healthy_members = list(members)
    if not leader and etcd_flags.get("initial-cluster") and len(members) == 1:
        leader = members[0]

    db_quota = etcd_flags.get("quota-backend-bytes")
    return {
        "members": members,
        "healthy_members": healthy_members,
        "leader": leader,
        "db_size": db_size,
        "db_quota": int(db_quota) if db_quota and db_quota.isdigit() else None,
        "snapshot_interval": etcd_flags.get("snapshot-count"),
        "peer_client_cert_auth": etcd_flags.get("peer-client-cert-auth"),
        "client_cert_auth": etcd_flags.get("client-cert-auth"),
        "initial_cluster": etcd_flags.get("initial-cluster"),
    }


def _parse_workloads(
    segments: dict[str, str], errors: dict[str, str]
) -> dict[str, Any]:
    ds_error = _segment_error(segments.get("daemonsets", ""))
    pods_error = _segment_error(segments.get("pods", ""))
    if ds_error:
        _record_error(errors, "workloads", ds_error)
    if pods_error:
        _record_error(errors, "workloads", pods_error)
    if ds_error or pods_error:
        return {"daemonsets": [], "pod_phases": {}}

    daemonsets: list[dict[str, Any]] = []
    pod_phases: dict[str, int] = {}
    try:
        ds_payload = _parse_segment_json(segments["daemonsets"])
        pods_payload = _parse_segment_json(segments["pods"])
        if not isinstance(ds_payload, dict) or not isinstance(ds_payload.get("items"), list):
            _record_error(errors, "workloads", "missing_field: items")
            return {"daemonsets": [], "pod_phases": {}}
        if not isinstance(pods_payload, dict) or not isinstance(pods_payload.get("items"), list):
            _record_error(errors, "workloads", "missing_field: items")
            return {"daemonsets": [], "pod_phases": {}}
        for item in ds_payload["items"]:
            if not isinstance(item, dict):
                continue
            metadata = item.get("metadata") or {}
            status = item.get("status") or {}
            daemonsets.append(
                {
                    "name": metadata.get("name"),
                    "desired": status.get("desiredNumberScheduled", 0),
                    "ready": status.get("numberReady", 0),
                    "available": status.get("numberAvailable", 0),
                }
            )
        for item in pods_payload["items"]:
            if not isinstance(item, dict):
                continue
            phase = (item.get("status") or {}).get("phase", "Unknown")
            pod_phases[phase] = pod_phases.get(phase, 0) + 1
    except (json.JSONDecodeError, AttributeError):
        _record_error(errors, "workloads", "invalid_workloads_json")
        return {"daemonsets": [], "pod_phases": {}}
    return {"daemonsets": daemonsets, "pod_phases": pod_phases}


def _parse_events(
    segments: dict[str, str], errors: dict[str, str]
) -> list[dict[str, Any]]:
    text = segments.get("events", "")
    error = _segment_error(text)
    if error:
        _record_error(errors, "events", error)
        return []
    try:
        payload = _parse_segment_json(text)
    except json.JSONDecodeError:
        _record_error(errors, "events", "invalid_events_json")
        return []
    if not isinstance(payload, dict):
        _record_error(errors, "events", "invalid_events_json")
        return []
    aggregated: dict[str, dict[str, Any]] = {}
    for item in payload.get("items", []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict) or item.get("type") != "Warning":
            continue
        reason = item.get("reason") or "Unknown"
        entry = aggregated.setdefault(
            reason, {"reason": reason, "count": 0, "message": item.get("message")}
        )
        entry["count"] += int(item.get("count") or 1)
    return sorted(
        aggregated.values(), key=lambda item: item["count"], reverse=True
    )[:_MAX_EVENT_REASONS]


def _parse_certificates(
    segments: dict[str, str], entry_mode: str, errors: dict[str, str]
) -> list[dict[str, Any]]:
    if entry_mode != "master_ssh":
        _record_error(errors, "certificates", "requires_master_ssh")
        return []
    text = segments.get("certificates", "")
    error = _segment_error(text, json_expected=False)
    if error:
        _record_error(errors, "certificates", error)
        return []
    certificates: list[dict[str, Any]] = []
    for line in text.splitlines():
        if "|" not in line:
            continue
        component, not_after = line.split("|", 1)
        certificates.append(
            {"component": component.strip(), "not_after": not_after.strip()}
        )
    return certificates


def _parse_networking(
    segments: dict[str, str],
    nodes: list[dict[str, Any]],
    manifests: dict[str, dict[str, str]],
    errors: dict[str, str],
) -> dict[str, Any]:
    cm_error = _segment_error(segments.get("configmaps", ""))
    ds_error = _segment_error(segments.get("all_daemonsets", ""))
    if cm_error:
        _record_error(errors, "networking", cm_error)
    if ds_error:
        _record_error(errors, "networking", ds_error)
    if cm_error or ds_error:
        return {}

    configmap_text = segments.get("configmaps", "")
    daemonset_text = segments.get("all_daemonsets", "")
    pod_cidr = None
    service_cidr = None
    vxlan_or_ipip_mode = None
    try:
        configmaps = _parse_segment_json(configmap_text).get("items", [])
        for item in configmaps:
            data = item.get("data") or {}
            for value in data.values():
                if not isinstance(value, str):
                    continue
                pod_cidr = pod_cidr or _search_pattern(value, r"podSubnet:\s*(\S+)")
                service_cidr = service_cidr or _search_pattern(
                    value, r"serviceSubnet:\s*(\S+)"
                )
                vxlan_or_ipip_mode = vxlan_or_ipip_mode or _search_pattern(
                    value, r'"Mode"\s*:\s*"([A-Za-z0-9_-]+)"'
                )
        daemonsets = _parse_segment_json(daemonset_text).get("items", [])
    except (json.JSONDecodeError, AttributeError):
        _record_error(errors, "networking", "invalid_networking_json")
        return {}

    cni_plugin = None
    for item in daemonsets:
        metadata = item.get("metadata") or {}
        name = str(metadata.get("name") or "")
        namespace = (metadata.get("namespace") or "").lower()
        if namespace == "kube-system" and any(
            token in name.lower()
            for token in ("calico", "flannel", "cilium", "weave", "cni")
        ):
            cni_plugin = name
            break

    apiserver_flags = next(
        (flags for flags in manifests.values() if "service-cluster-ip-range" in flags),
        {},
    )
    service_cidr = service_cidr or apiserver_flags.get("service-cluster-ip-range")
    if not pod_cidr:
        pod_cidrs = {
            node.get("pod_cidr")
            for node in nodes
            if isinstance(node.get("pod_cidr"), str)
        }
        pod_cidr = next(iter(pod_cidrs)) if len(pod_cidrs) == 1 else None

    return {
        "pod_cidr": pod_cidr,
        "service_cidr": service_cidr,
        "cni_plugin": cni_plugin,
        "vxlan_or_ipip_mode": vxlan_or_ipip_mode,
    }


def _search_pattern(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1) if match else None
