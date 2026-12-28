from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.k8s_cluster.cluster_checks import (
    build_cluster_checks,
    run_cluster_checks,
)
from src.core.models import (
    CheckStatus,
    ClusterInfo,
    ExecutionContext,
    ExecutionMode,
    SuggestedFixStatus,
    TargetConfig,
)


def _context() -> ExecutionContext:
    return ExecutionContext(
        target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path("/tmp")
    )


def _healthy_cluster() -> ClusterInfo:
    return ClusterInfo(
        cluster_name="prod-main",
        entry_mode="master_ssh",
        environment_type="physical",
        api_status={
            "ready": True,
            "live": True,
            "git_version": "v1.28.2",
        },
        nodes=[
            {
                "name": "node-1",
                "internal_ip": "10.0.0.2",
                "ready": True,
                "unschedulable": False,
                "kubelet_version": "v1.28.1",
                "conditions": [{"type": "Ready", "status": "True"}],
            }
        ],
        control_plane={
            "scheduler_lease": {"holder_identity": "master-1"},
            "controller_manager_lease": {"holder_identity": "master-1"},
            "apiserver_flags": {
                "authorization-mode": "Node,RBAC",
                "insecure-port": "0",
                "service-cluster-ip-range": "10.96.0.0/12",
                "etcd-cafile": "/etc/kubernetes/pki/etcd/ca.crt",
            },
            "controller_manager_flags": {},
            "scheduler_flags": {},
            "etcd_flags": {},
        },
        etcd={
            "members": ["master-1"],
            "healthy_members": ["master-1"],
            "leader": "master-1",
            "db_size": 100,
            "db_quota": 1000,
            "peer_client_cert_auth": "true",
            "client_cert_auth": "true",
            "initial_cluster": "master-1=https://10.0.0.2:2380",
        },
        workloads={
            "daemonsets": [
                {"name": "kube-proxy", "desired": 1, "ready": 1, "available": 1}
            ],
            "pod_phases": {"Running": 3},
        },
        events=[],
        certificates=[{"component": "apiserver", "not_after": "2027"}],
        networking={
            "pod_cidr": "10.244.0.0/16",
            "service_cidr": "10.96.0.0/12",
            "cni_plugin": "kube-flannel-ds",
            "vxlan_or_ipip_mode": "vxlan",
        },
        collection_errors={},
    )


def _status_by_id(results: list) -> dict[str, object]:
    return {item.check_id: item for item in results}


class ClusterChecksTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.context = _context()
        self.checks = build_cluster_checks()

    def test_all_nine_rules_pass_and_are_read_only(self) -> None:
        results = run_cluster_checks(self.checks, self.context, _healthy_cluster())
        self.assertEqual(len(results), 9)
        for item in results:
            with self.subTest(check_id=item.check_id):
                self.assertEqual(item.status, CheckStatus.PASS)
                self.assertEqual(item.suggested_fix, SuggestedFixStatus.FALSE)
                self.assertFalse(item.can_auto_fix)
                self.assertIsNone(item.suggested_fix_details)
                self.assertEqual(item.target, "prod-main")
                self.assertEqual(item.environment_type, "physical")
                self.assertIn("作用：", item.summary)

    def test_api_ready_and_node_ready_failures(self) -> None:
        info = _healthy_cluster()
        info.api_status["ready"] = False
        info.nodes[0]["ready"] = False
        info.nodes[0]["unschedulable"] = True
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.api_ready"].status, CheckStatus.FAIL)
        self.assertEqual(by_id["cluster.node_ready"].status, CheckStatus.FAIL)
        self.assertEqual(len(by_id["cluster.node_ready"].details["abnormal_nodes"]), 1)

    def test_version_skew_warn_and_missing_version_error(self) -> None:
        info = _healthy_cluster()
        info.nodes[0]["kubelet_version"] = "v1.26.1"
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.version_skew"].status, CheckStatus.WARN)
        self.assertEqual(by_id["cluster.version_skew"].details["threshold"], 1)

        info.nodes[0]["kubelet_version"] = None
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.version_skew"].status, CheckStatus.ERROR)
        self.assertEqual(
            by_id["cluster.version_skew"].suggested_fix, SuggestedFixStatus.UNKNOWN
        )

    def test_control_plane_leases_failure(self) -> None:
        info = _healthy_cluster()
        info.control_plane["scheduler_lease"] = None
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.control_plane_leases"].status, CheckStatus.FAIL)

    def test_etcd_health_thresholds_and_membership(self) -> None:
        info = _healthy_cluster()
        info.etcd["db_size"] = 850
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.etcd_health"].status, CheckStatus.WARN)
        self.assertEqual(by_id["cluster.etcd_health"].details["db_usage_percent"], 85.0)

        info.etcd["db_size"] = 920
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.etcd_health"].status, CheckStatus.FAIL)

        info.etcd["db_size"] = 100
        info.etcd["members"] = ["master-1", "master-2"]
        info.etcd["healthy_members"] = ["master-1"]
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.etcd_health"].status, CheckStatus.FAIL)

        info.etcd["healthy_members"] = ["master-1", "master-2"]
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.etcd_health"].status, CheckStatus.WARN)

    def test_etcd_config_auth_and_missing_flags(self) -> None:
        info = _healthy_cluster()
        info.etcd["peer_client_cert_auth"] = "false"
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.etcd_config"].status, CheckStatus.FAIL)

        info.etcd = {}
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.etcd_config"].status, CheckStatus.ERROR)
        self.assertEqual(
            by_id["cluster.etcd_config"].suggested_fix, SuggestedFixStatus.UNKNOWN
        )

    def test_apiserver_config_checks(self) -> None:
        info = _healthy_cluster()
        info.control_plane["apiserver_flags"]["authorization-mode"] = "AlwaysAllow"
        info.control_plane["apiserver_flags"]["insecure-port"] = "8080"
        info.networking["pod_cidr"] = "10.96.0.0/12"
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        result = by_id["cluster.apiserver_config"]
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertGreaterEqual(len(result.details["reasons"]), 3)

        info.control_plane["apiserver_flags"].pop("etcd-cafile")
        info.control_plane["apiserver_flags"]["authorization-mode"] = "Node,RBAC"
        info.control_plane["apiserver_flags"]["insecure-port"] = "0"
        info.networking["pod_cidr"] = "10.244.0.0/16"
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.apiserver_config"].status, CheckStatus.WARN)

    def test_workloads_and_event_warnings(self) -> None:
        info = _healthy_cluster()
        info.workloads["daemonsets"][0]["ready"] = 0
        info.events = [{"reason": "FailedScheduling", "count": 2}]
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        self.assertEqual(by_id["cluster.kube_system_workloads"].status, CheckStatus.WARN)
        self.assertEqual(by_id["cluster.event_warnings"].status, CheckStatus.WARN)

    def test_collection_errors_override_to_unknown(self) -> None:
        info = _healthy_cluster()
        info.collection_errors = {
            "api_status": "curl timeout",
            "control_plane.manifests": "requires_master_ssh",
            "etcd": "requires_master_ssh",
        }
        by_id = _status_by_id(run_cluster_checks(self.checks, self.context, info))
        for check_id in (
            "cluster.api_ready",
            "cluster.version_skew",
            "cluster.apiserver_config",
            "cluster.etcd_health",
            "cluster.etcd_config",
        ):
            with self.subTest(check_id=check_id):
                self.assertEqual(by_id[check_id].status, CheckStatus.ERROR)
                self.assertEqual(
                    by_id[check_id].suggested_fix, SuggestedFixStatus.UNKNOWN
                )
                self.assertIn("collection_error", by_id[check_id].details)
        # 未受采集错误影响的规则仍保持判定能力。
        self.assertEqual(by_id["cluster.node_ready"].status, CheckStatus.PASS)
        self.assertEqual(by_id["cluster.control_plane_leases"].status, CheckStatus.PASS)


if __name__ == "__main__":
    unittest.main()
