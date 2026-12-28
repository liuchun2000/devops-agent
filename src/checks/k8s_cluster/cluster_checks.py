from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any

from src.checks.base import BaseClusterCheck
from src.checks.thresholds import threshold_value
from src.core.exceptions import DevOpsAgentError
from src.core.models import (
    CheckResult,
    CheckStatus,
    ClusterInfo,
    ExecutionContext,
    Severity,
    SuggestedFixStatus,
)

ETCD_DB_WARN_PERCENT = 80.0
ETCD_DB_FAIL_PERCENT = 90.0
MAX_VERSION_SKEW = 1


def _target(cluster_info: ClusterInfo) -> str:
    return cluster_info.cluster_name


def _result(
    context: ExecutionContext,
    cluster_info: ClusterInfo,
    check_id: str,
    status: CheckStatus,
    severity: Severity,
    summary: str,
    details: dict[str, Any],
    suggested_fix: SuggestedFixStatus = SuggestedFixStatus.FALSE,
) -> CheckResult:
    effect = details.get("effect")
    readable_summary = f"{summary}，作用：{effect}" if effect else summary
    return CheckResult(
        target=_target(cluster_info),
        environment_type=cluster_info.environment_type,
        check_id=check_id,
        status=status,
        severity=severity,
        summary=readable_summary,
        details=details,
        suggested_fix=suggested_fix,
    )


def _error_result(
    context: ExecutionContext,
    cluster_info: ClusterInfo,
    check_id: str,
    summary: str,
    error: str,
) -> CheckResult:
    return _result(
        context,
        cluster_info,
        check_id,
        CheckStatus.ERROR,
        Severity.ERROR,
        summary,
        {"collection_error": error},
        SuggestedFixStatus.UNKNOWN,
    )


def _collection_error(cluster_info: ClusterInfo, groups: tuple[str, ...]) -> str | None:
    for group in groups:
        if group in cluster_info.collection_errors:
            return f"{group}: {cluster_info.collection_errors[group]}"
    return None


def _minor_version(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, str):
        return None
    match = re.match(r"^v?(\d+)\.(\d+)", value.strip())
    return (int(match.group(1)), int(match.group(2))) if match else None


def _cidrs_overlap(left: str, right: str) -> bool | None:
    try:
        return ipaddress.ip_network(left, strict=False).overlaps(
            ipaddress.ip_network(right, strict=False)
        )
    except ValueError:
        return None


@dataclass(slots=True)
class ClusterAPIReadyCheck(BaseClusterCheck):
    check_id: str = "cluster.api_ready"
    required_groups: tuple[str, ...] = ("api_status",)
    effect: str = "确认控制面 API 可正常响应"

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 apiserver 就绪与存活状态"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        api_status = cluster_info.api_status
        ready = bool(api_status.get("ready"))
        live = bool(api_status.get("live"))
        details = {
            "effect": self.effect,
            "ready": ready,
            "live": live,
            "git_version": api_status.get("git_version"),
        }
        if ready and live:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.ERROR,
            summary, details, SuggestedFixStatus.FALSE,
        )


@dataclass(slots=True)
class ClusterNodeReadyCheck(BaseClusterCheck):
    check_id: str = "cluster.node_ready"
    required_groups: tuple[str, ...] = ("nodes",)
    effect: str = "识别异常或不可调度节点，避免业务 Pod 无可用调度目标"

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查集群所有 Node 就绪状态"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        abnormal = [
            {
                "name": node.get("name"),
                "ready": node.get("ready"),
                "unschedulable": node.get("unschedulable"),
                "conditions": node.get("conditions"),
            }
            for node in cluster_info.nodes
            if not node.get("ready") or node.get("unschedulable")
        ]
        details = {
            "effect": self.effect,
            "total_nodes": len(cluster_info.nodes),
            "abnormal_nodes": abnormal,
        }
        if abnormal or not cluster_info.nodes:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.ERROR,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


@dataclass(slots=True)
class ClusterVersionSkewCheck(BaseClusterCheck):
    check_id: str = "cluster.version_skew"
    required_groups: tuple[str, ...] = ("api_status", "nodes")
    effect: str = "控制 kubelet 与 apiserver 版本偏差，避免兼容性问题"
    max_skew: int = MAX_VERSION_SKEW

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 kubelet 与 apiserver 版本偏差"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        api_version = _minor_version(cluster_info.api_status.get("git_version"))
        node_versions = {
            str(node.get("name")): node.get("kubelet_version")
            for node in cluster_info.nodes
        }
        parsed = {name: _minor_version(value) for name, value in node_versions.items()}
        if api_version is None or not parsed or any(
            version is None for version in parsed.values()
        ):
            return _error_result(
                context,
                cluster_info,
                self.check_id,
                summary,
                "missing_version_fields",
            )
        skewed = {
            name: node_versions[name]
            for name, version in parsed.items()
            if version[0] != api_version[0]
            or abs(version[1] - api_version[1]) > self.max_skew
        }
        details = {
            "effect": self.effect,
            "threshold": self.max_skew,
            "apiserver_version": cluster_info.api_status.get("git_version"),
            "node_versions": node_versions,
            "skewed_nodes": skewed,
        }
        if skewed:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


@dataclass(slots=True)
class ClusterControlPlaneLeasesCheck(BaseClusterCheck):
    check_id: str = "cluster.control_plane_leases"
    required_groups: tuple[str, ...] = ("control_plane.leases",)
    effect: str = "确认 scheduler 与 controller-manager 持有有效 leader lease"

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查控制面组件 leader lease"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        control_plane = cluster_info.control_plane
        scheduler = control_plane.get("scheduler_lease")
        controller = control_plane.get("controller_manager_lease")
        details = {
            "effect": self.effect,
            "scheduler_lease": scheduler,
            "controller_manager_lease": controller,
        }
        if scheduler and scheduler.get("holder_identity") and controller and controller.get("holder_identity"):
            return _result(
                context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.ERROR,
            summary, details,
        )


@dataclass(slots=True)
class ClusterEtcdHealthCheck(BaseClusterCheck):
    check_id: str = "cluster.etcd_health"
    required_groups: tuple[str, ...] = ("etcd",)
    effect: str = "确认 etcd 成员健康、成员数为奇数且数据库配额充足"
    db_warn_percent: float = ETCD_DB_WARN_PERCENT
    db_fail_percent: float = ETCD_DB_FAIL_PERCENT

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 etcd 成员健康与数据库使用率"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        db_warn_percent = threshold_value(
            context, "etcd_db_usage_percent", "warn", self.db_warn_percent
        )
        db_fail_percent = threshold_value(
            context, "etcd_db_usage_percent", "fail", self.db_fail_percent
        )
        etcd = cluster_info.etcd
        members = etcd.get("members") or []
        healthy = set(etcd.get("healthy_members") or [])
        db_size = etcd.get("db_size")
        db_quota = etcd.get("db_quota")
        db_usage_percent = (
            round(db_size / db_quota * 100, 2)
            if isinstance(db_size, int) and isinstance(db_quota, int) and db_quota > 0
            else None
        )
        details = {
            "effect": self.effect,
            "members": members,
            "healthy_members": etcd.get("healthy_members") or [],
            "leader": etcd.get("leader"),
            "db_size": db_size,
            "db_quota": db_quota,
            "db_usage_percent": db_usage_percent,
            "thresholds": {"warn": db_warn_percent, "fail": db_fail_percent},
        }
        if not members or set(members) - healthy:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.ERROR,
                summary, details,
            )
        if db_usage_percent is not None and db_usage_percent >= db_fail_percent:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.WARNING,
                summary, details,
            )
        if len(members) % 2 == 0:
            details["reason"] = "etcd 成员数为偶数，投票容错能力不足"
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        if db_usage_percent is not None and db_usage_percent >= db_warn_percent:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


@dataclass(slots=True)
class ClusterEtcdConfigCheck(BaseClusterCheck):
    check_id: str = "cluster.etcd_config"
    required_groups: tuple[str, ...] = ("etcd",)
    effect: str = "确认 etcd 证书认证与数据目录配置合理"
    data_dir_warn_percent: float = 85.0

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 etcd 静态配置与证书认证"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        etcd = cluster_info.etcd
        peer_auth = etcd.get("peer_client_cert_auth")
        client_auth = etcd.get("client_cert_auth")
        initial_cluster = etcd.get("initial_cluster")
        members = etcd.get("members") or []
        data_dir_usage = etcd.get("data_dir_usage")
        details = {
            "effect": self.effect,
            "peer_client_cert_auth": peer_auth,
            "client_cert_auth": client_auth,
            "initial_cluster": initial_cluster,
            "member_count": len(members),
            "data_dir_usage": data_dir_usage,
            "data_dir_threshold": self.data_dir_warn_percent,
            "config_consistency": "unverifiable_single_master",
        }
        if peer_auth is None and client_auth is None and not initial_cluster:
            return _error_result(
                context, cluster_info, self.check_id, summary, "missing_etcd_config_flags"
            )
        if str(peer_auth).lower() == "false" or str(client_auth).lower() == "false":
            details["reason"] = "etcd 未启用 peer/client 证书认证"
            return _result(
                context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.WARNING,
                summary, details,
            )
        if initial_cluster and members and len(initial_cluster.split(",")) != len(members):
            details["reason"] = "initial-cluster 配置成员数与运行时成员数不一致"
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        if isinstance(data_dir_usage, (int, float)) and data_dir_usage >= self.data_dir_warn_percent:
            details["reason"] = "etcd 数据目录所在磁盘使用率超过阈值"
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


@dataclass(slots=True)
class ClusterApiserverConfigCheck(BaseClusterCheck):
    check_id: str = "cluster.apiserver_config"
    required_groups: tuple[str, ...] = ("control_plane.manifests", "networking")
    effect: str = "核对 apiserver 授权、安全端口、CIDR 与 etcd 证书协同配置"

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 apiserver 关键配置与网络协同"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        flags = cluster_info.control_plane.get("apiserver_flags") or {}
        if not flags:
            return _error_result(
                context, cluster_info, self.check_id, summary, "missing_apiserver_flags"
            )
        auth_modes = {
            mode.strip()
            for mode in str(flags.get("authorization-mode", "")).split(",")
            if mode.strip()
        }
        insecure_port = flags.get("insecure-port")
        service_cidr = cluster_info.networking.get("service_cidr")
        pod_cidr = cluster_info.networking.get("pod_cidr")
        overlap = (
            _cidrs_overlap(service_cidr, pod_cidr)
            if service_cidr and pod_cidr
            else None
        )
        etcd_tls = any(
            key in flags for key in ("etcd-cafile", "etcd-certfile", "etcd-keyfile")
        ) or str(flags.get("etcd-servers", "")).startswith("https://")
        details = {
            "effect": self.effect,
            "authorization_mode": flags.get("authorization-mode"),
            "insecure_port": insecure_port,
            "service_cidr": service_cidr,
            "pod_cidr": pod_cidr,
            "cidr_overlap": overlap,
            "etcd_tls_configured": etcd_tls,
            "expected_authorization_modes": ["Node", "RBAC"],
        }
        failures: list[str] = []
        warnings: list[str] = []
        if not {"Node", "RBAC"}.issubset(auth_modes):
            failures.append("authorization-mode 未同时包含 Node 与 RBAC")
        if insecure_port is not None and str(insecure_port) != "0":
            failures.append("启用了非安全的 insecure-port")
        if overlap:
            failures.append("service-cluster-ip-range 与 podCIDR 重叠")
        if overlap is None:
            warnings.append("未能同时采集 service CIDR 与 pod CIDR，无法判定是否重叠")
        if not etcd_tls:
            warnings.append("未发现 etcd 对端证书配置")
        if failures:
            details["reasons"] = failures + warnings
            return _result(
                context, cluster_info, self.check_id, CheckStatus.FAIL, Severity.WARNING,
                summary, details,
            )
        if warnings:
            details["reasons"] = warnings
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


@dataclass(slots=True)
class ClusterKubeSystemWorkloadsCheck(BaseClusterCheck):
    check_id: str = "cluster.kube_system_workloads"
    required_groups: tuple[str, ...] = ("workloads",)
    effect: str = "确认 kube-system DaemonSet 覆盖全部预期节点"

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 kube-system DaemonSet 就绪情况"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        daemonsets = cluster_info.workloads.get("daemonsets") or []
        abnormal = [
            ds
            for ds in daemonsets
            if ds.get("desired") != ds.get("ready")
        ]
        details = {
            "effect": self.effect,
            "daemonsets": daemonsets,
            "pod_phases": cluster_info.workloads.get("pod_phases") or {},
            "abnormal_daemonsets": abnormal,
        }
        if abnormal:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


@dataclass(slots=True)
class ClusterEventWarningsCheck(BaseClusterCheck):
    check_id: str = "cluster.event_warnings"
    required_groups: tuple[str, ...] = ("events",)
    effect: str = "汇总近期 Warning 事件，提示潜在异常原因"

    def run(self, context: ExecutionContext, cluster_info: ClusterInfo) -> CheckResult:
        summary = "检查 kube-system 近期 Warning 事件"
        error = _collection_error(cluster_info, self.required_groups)
        if error:
            return _error_result(context, cluster_info, self.check_id, summary, error)
        events = cluster_info.events
        details = {"effect": self.effect, "warning_reasons": events}
        if events:
            return _result(
                context, cluster_info, self.check_id, CheckStatus.WARN, Severity.WARNING,
                summary, details,
            )
        return _result(
            context, cluster_info, self.check_id, CheckStatus.PASS, Severity.INFO,
            summary, details,
        )


def build_cluster_checks() -> list[BaseClusterCheck]:
    """按设计清单装配全部 9 条集群级只读规则。"""
    return [
        ClusterAPIReadyCheck(),
        ClusterNodeReadyCheck(),
        ClusterVersionSkewCheck(),
        ClusterControlPlaneLeasesCheck(),
        ClusterEtcdHealthCheck(),
        ClusterEtcdConfigCheck(),
        ClusterApiserverConfigCheck(),
        ClusterKubeSystemWorkloadsCheck(),
        ClusterEventWarningsCheck(),
    ]


def run_cluster_checks(
    checks: list[BaseClusterCheck],
    context: ExecutionContext,
    cluster_info: ClusterInfo,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for check in checks:
        try:
            results.append(check.run(context, cluster_info))
        except DevOpsAgentError as exc:
            results.append(
                CheckResult(
                    target=_target(cluster_info),
                    environment_type=cluster_info.environment_type,
                    check_id=check.check_id,
                    status=CheckStatus.ERROR,
                    severity=Severity.ERROR,
                    summary="规则执行失败",
                    details={"error": str(exc)},
                    suggested_fix=SuggestedFixStatus.UNKNOWN,
                )
            )
    return results
