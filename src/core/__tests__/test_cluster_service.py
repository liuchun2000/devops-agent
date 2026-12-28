from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.checks.k8s_cluster.__tests__.test_cluster_checks import _healthy_cluster
from src.core.exceptions import ConfigurationError, ExecutionError
from src.core.models import (
    ClusterInfo,
    CommandResult,
    ExecutionMode,
    K8sClusterConfig,
    TargetRole,
)
from src.core.service import (
    AgentService,
    parse_check_results,
    parse_cluster_check_results,
)
from src.detectors.k8s_cluster import K8sClusterDetector
from src.detectors.system import DEFAULT_COLLECTION_SCRIPT
from src.executors.base import BaseExecutor


class FakeNodeExecutor(BaseExecutor):
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def run(self, command: str, timeout: int = 30) -> CommandResult:
        return CommandResult(
            command=command,
            return_code=0,
            stdout=json.dumps(self.payload),
            stderr="",
            duration_ms=1,
        )


def _node_collection_payload() -> dict:
    return {
        "hostname": "node-1",
        "os_type": "Linux",
        "os_version": "Ubuntu 22.04",
        "kernel_version": "5.15.0",
        "virtualization_type": "physical",
        "target_role": "k8s-node",
        "cpu_usage_percent": 10,
        "memory_usage_percent": 20,
        "disk_usage_percent": 30,
        "network_default_interface": "eth0",
        "network_rx_bytes": 1,
        "network_tx_bytes": 2,
        "sysctl": {
            "net.ipv4.tcp_syncookies": "1",
            "net.ipv4.ip_forward": "0",
            "net.bridge.bridge-nf-call-iptables": "1",
            "net.bridge.bridge-nf-call-ip6tables": "1",
            "net.netfilter.nf_conntrack_tcp_be_liberal": "1",
        },
        "config_values": {
            "os_release_id": "ubuntu",
            "os_release_version_id": "22.04",
            "os_release_id_like": "debian",
        },
        "vm_insights": {},
        "os_profile": {},
        "partitions": [
            {
                "mountpoint": "/",
                "device": "/dev/sda1",
                "fstype": "ext4",
                "used_percent": 30,
                "inode_used_percent": 10,
                "disk_type": "ssd",
                "virtual": False,
            }
        ],
        "node_plugins": {
            "cni": {
                "available": True,
                "config_file": "/etc/cni/net.d/10-flannel.conflist",
                "plugin": "flannel",
                "cni_version": "0.3.1",
                "pod_cidr": "10.244.0.0/16",
                "binaries": {"flannel": True, "loopback": True, "portmap": True},
            },
            "cri": {
                "available": True,
                "runtime": "containerd",
                "sandbox_image": "registry.k8s.io/pause:3.9",
                "systemd_cgroup": True,
                "socket_path": "/run/containerd/containerd.sock",
                "config_file": "/etc/containerd/config.toml",
            },
            "kubelet": {
                "available": True,
                "config_file": "/var/lib/kubelet/config.yaml",
                "cgroup_driver": "systemd",
                "network_plugin": "cni",
                "resolv_conf": "/run/systemd/resolve/resolv.conf",
                "pause_image": "registry.k8s.io/pause:3.9",
                "runtime_endpoint": "unix:///run/containerd/containerd.sock",
            },
        },
        "gpu": {"present": False, "vendor": None, "devices": [], "driver_version": None},
        "network_link": {
            "interface": "eth0",
            "available": True,
            "speed_mbps": 10000,
            "duplex": "full",
            "link": True,
            "supported_max_mbps": 10000,
        },
        "network_bandwidth": {
            "interface": "eth0",
            "available": True,
            "interval_seconds": 1,
            "rx_rate_mbps": 10,
            "tx_rate_mbps": 5,
            "link_speed_mbps": 10000,
            "utilization_percent": 0.1,
        },
        "hardware": {
            "inventory": {
                "available": True,
                "manufacturer": "Dell Inc.",
                "product_name": "PowerEdge R750",
                "bios_version": "1.2.3",
                "memory_modules": 2,
                "cpu_sockets": 1,
            },
            "storage_smart": {
                "available": True,
                "disks": [
                    {
                        "device": "/dev/sda",
                        "health": "passed",
                        "temperature_celsius": 35,
                        "reallocated_sectors": 0,
                        "media_errors": 0,
                    }
                ],
            },
            "memory_ecc": {
                "available": True,
                "corrected_total": 0,
                "uncorrected_total": 0,
            },
            "cpu_mce": {
                "available": True,
                "corrected_errors": 0,
                "dmesg_mce_events": 0,
            },
            "ipmi": {
                "available": True,
                "sensors_total": 4,
                "abnormal_count": 0,
                "abnormal_sensors": [],
            },
        },
        "tools": {
            "nvidia-smi": True,
            "rocm-smi": False,
            "ethtool": True,
            "smartctl": True,
            "ipmitool": True,
            "dmidecode": True,
            "lspci": True,
        },
        "collection_errors": {},
    }


class ClusterServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)
        shell_dir = self.workspace / "src/shell"
        shell_dir.mkdir(parents=True)
        shutil.copyfile(
            DEFAULT_COLLECTION_SCRIPT, shell_dir / "collect_system_info.sh"
        )
        self.service = AgentService(self.workspace)
        self.config = K8sClusterConfig(cluster_name="prod-main")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_check_cluster_output_contract_and_oplog(self) -> None:
        info = _healthy_cluster()
        with patch.object(self.service.cluster_detector, "detect", return_value=info):
            payload = self.service.check_cluster(self.config)

        self.assertEqual(payload["cluster"], "prod-main")
        self.assertEqual(payload["scope"], "k8s-cluster")
        self.assertEqual(payload["target_role"], "k8s-node")
        self.assertEqual(payload["environment_type"], "physical")
        self.assertEqual(payload["node_scope"], "none")
        self.assertEqual(set(payload["control_plane"]), {
            "api_status", "nodes", "control_plane", "etcd", "workloads",
            "events", "certificates", "networking",
        })
        self.assertEqual(len(payload["results"]), 9)
        self.assertEqual(payload["nodes"], [])
        self.assertEqual(payload["node_collection_errors"], {})
        self.assertEqual(payload["summary"]["total_nodes"], 1)
        self.assertEqual(payload["summary"]["checked_nodes"], 0)
        self.assertEqual(payload["collection_errors"], {})

        logs = list((self.workspace / "oplog").glob("modify-check-k8s-*.log"))
        self.assertEqual(len(logs), 1)
        logged = json.loads(logs[0].read_text(encoding="utf-8"))
        self.assertEqual(logged["cluster"], "prod-main")
        self.assertEqual(len(logged["results"]), 9)

    def test_invalid_node_scope_rejected(self) -> None:
        config = K8sClusterConfig(cluster_name="prod-main", node_scope="bogus")
        with patch.object(
            self.service.cluster_detector, "detect", return_value=_healthy_cluster()
        ):
            with self.assertRaises(ConfigurationError):
                self.service.check_cluster(config)

    def test_node_scope_all_checks_nodes_and_degrades_unreachable(self) -> None:
        info = _healthy_cluster()
        info.nodes = [
            {"name": "node-1", "internal_ip": "10.0.0.2", "ready": True},
            {"name": "node-2", "internal_ip": "10.0.0.3", "ready": False},
        ]
        config = K8sClusterConfig(
            cluster_name="prod-main",
            node_scope="all",
            node_ssh_template={"user": "root", "port": 22, "password": "node-pass"},
        )
        seen_targets = []

        def fake_build_executor(context):
            seen_targets.append(context.target)
            if context.target.host == "10.0.0.3":
                raise ExecutionError("ssh connection failed TARGET_PASSWORD=node-pass")
            return FakeNodeExecutor(_node_collection_payload())

        with patch.object(
            self.service.cluster_detector, "detect", return_value=info
        ), patch("src.core.service.build_executor", side_effect=fake_build_executor):
            payload = self.service.check_cluster(config)

        self.assertEqual(payload["node_scope"], "all")
        self.assertEqual(payload["summary"], {
            "total_nodes": 2,
            "checked_nodes": 1,
            "unreachable_nodes": 1,
            "issue_nodes": 0,
        })
        by_name = {entry["name"]: entry for entry in payload["nodes"]}
        self.assertIsNotNone(by_name["node-1"]["check"])
        self.assertIsNone(by_name["node-1"]["error"])
        self.assertEqual(by_name["node-1"]["api_ready"], True)
        self.assertIsNone(by_name["node-2"]["check"])
        self.assertEqual(by_name["node-2"]["error"]["code"], "node_collection_failed")
        self.assertNotIn("node-pass", by_name["node-2"]["error"]["message"])
        self.assertIn("***", by_name["node-2"]["error"]["message"])
        self.assertIn("node_collection_failed", payload["node_collection_errors"]["node-2"])

        node_targets = [target for target in seen_targets if target.host.startswith("10.0.0.")]
        self.assertTrue(node_targets)
        for target in node_targets:
            self.assertEqual(target.role, TargetRole.K8S_NODE)
            self.assertEqual(target.mode, ExecutionMode.SSH)
        self.assertEqual(node_targets[0].user, "root")
        self.assertEqual(node_targets[0].password, "node-pass")

        logs = list((self.workspace / "oplog").glob("modify-check-k8s-*.log"))
        self.assertEqual(len(logs), 1)
        logged = json.loads(logs[0].read_text(encoding="utf-8"))
        self.assertEqual(logged["summary"]["unreachable_nodes"], 1)
        self.assertIn("node-2", logged["node_collection_errors"])

    def test_node_credential_exception_overrides_template(self) -> None:
        third_depend = self.workspace / "third-depend"
        third_depend.mkdir(parents=True)
        (third_depend / "exception-node.json").write_text(
            json.dumps(
                {
                    "mode": "ssh",
                    "host": "ignored-host",
                    "user": "special",
                    "port": 2222,
                    "password": "exception-pass",
                    "role": "physical",
                }
            ),
            encoding="utf-8",
        )
        config = K8sClusterConfig(
            cluster_name="prod-main",
            node_scope="explicit",
            explicit_nodes=["node-1"],
            node_ssh_template={"user": "template-user", "password": "template-pass"},
            node_credential_exceptions={"node-1": "exception-node.json"},
        )
        seen_targets = []

        def fake_build_executor(context):
            seen_targets.append(context.target)
            return FakeNodeExecutor(_node_collection_payload())

        with patch.object(
            self.service.cluster_detector, "detect", return_value=_healthy_cluster()
        ), patch("src.core.service.build_executor", side_effect=fake_build_executor):
            payload = self.service.check_cluster(config)

        self.assertEqual(len(payload["nodes"]), 1)
        node_target = [target for target in seen_targets if target.host == "10.0.0.2"][0]
        self.assertEqual(node_target.user, "special")
        self.assertEqual(node_target.port, 2222)
        self.assertEqual(node_target.password, "exception-pass")
        self.assertEqual(node_target.role, TargetRole.K8S_NODE)

    def test_node_template_password_ref_does_not_store_plaintext(self) -> None:
        third_depend = self.workspace / "third-depend"
        third_depend.mkdir(parents=True)
        (third_depend / "node-pass.txt").write_text("file-pass\n", encoding="utf-8")
        os.environ["DEVOPS_TEST_NODE_PASSWORD"] = "env-pass"
        seen_targets = []

        def fake_build_executor(context):
            seen_targets.append(context.target)
            return FakeNodeExecutor(_node_collection_payload())

        try:
            for password_ref, expected in (
                ("env:DEVOPS_TEST_NODE_PASSWORD", "env-pass"),
                ("node-pass.txt", "file-pass"),
            ):
                config = K8sClusterConfig(
                    cluster_name="prod-main",
                    node_scope="explicit",
                    explicit_nodes=["node-1"],
                    node_ssh_template={"user": "root", "password_ref": password_ref},
                )
                with patch.object(
                    self.service.cluster_detector, "detect", return_value=_healthy_cluster()
                ), patch(
                    "src.core.service.build_executor", side_effect=fake_build_executor
                ):
                    self.service.check_cluster(config)
                node_target = [t for t in seen_targets if t.host == "10.0.0.2"][-1]
                self.assertEqual(node_target.password, expected)
        finally:
            del os.environ["DEVOPS_TEST_NODE_PASSWORD"]

    def test_explicit_nodes_run_when_api_unavailable(self) -> None:
        info = ClusterInfo(
            cluster_name="prod-main",
            entry_mode="direct_api",
            nodes=[],
            collection_errors={"nodes": "requires_master_ssh"},
        )
        config = K8sClusterConfig(
            cluster_name="prod-main",
            entry_mode="direct_api",
            api_server="https://127.0.0.1:6443",
            node_scope="explicit",
            explicit_nodes=["10.0.0.9"],
            node_ssh_template={"user": "root", "password": "node-pass"},
        )
        with patch.object(
            self.service.cluster_detector, "detect", return_value=info
        ), patch(
            "src.core.service.build_executor",
            return_value=FakeNodeExecutor(_node_collection_payload()),
        ):
            payload = self.service.check_cluster(config)

        self.assertEqual(len(payload["nodes"]), 1)
        entry = payload["nodes"][0]
        self.assertEqual(entry["name"], "10.0.0.9")
        self.assertEqual(entry["internal_ip"], "10.0.0.9")
        self.assertIsNone(entry["api_ready"])
        self.assertIsNotNone(entry["check"])
        self.assertEqual(payload["node_collection_errors"], {})
        self.assertEqual(payload["summary"]["checked_nodes"], 1)
        self.assertEqual(payload["summary"]["total_nodes"], 1)

    def test_node_scope_exceeds_max_nodes_rejected(self) -> None:
        info = _healthy_cluster()
        info.nodes = [
            {"name": "node-1", "internal_ip": "10.0.0.2", "ready": True},
            {"name": "node-2", "internal_ip": "10.0.0.3", "ready": True},
        ]
        config = K8sClusterConfig(
            cluster_name="prod-main", node_scope="all", max_nodes=1
        )
        with patch.object(
            self.service.cluster_detector, "detect", return_value=info
        ):
            with self.assertRaises(ConfigurationError):
                self.service.check_cluster(config)

    def test_parse_cluster_check_results_aggregates_node_plan(self) -> None:
        node_result = {
            "target": "10.0.0.2",
            "environment_type": "physical",
            "check_id": "kernel.tcp_syncookies",
            "status": "fail",
            "severity": "warning",
            "summary": "检查 TCP SYN cookies 是否启用",
            "details": {
                "setting_key": "net.ipv4.tcp_syncookies",
                "expected": "1",
                "actual": "0",
            },
            "suggested_fix": "true",
            "suggested_fix_details": {
                "fix_id": "fix-kernel.tcp_syncookies",
                "description": "调整参数",
                "command_preview": "sysctl -w net.ipv4.tcp_syncookies=1",
                "effect": "立即生效",
                "impact": "低风险",
                "can_auto_fix": True,
            },
            "can_auto_fix": True,
        }
        info = _healthy_cluster()
        with patch.object(self.service.cluster_detector, "detect", return_value=info):
            payload = self.service.check_cluster(self.config)
        payload["nodes"] = [
            {
                "name": "node-1",
                "internal_ip": "10.0.0.2",
                "api_ready": True,
                "check": {"results": [node_result]},
                "error": None,
            },
            {
                "name": "node-2",
                "internal_ip": "10.0.0.3",
                "api_ready": False,
                "check": None,
                "error": {"code": "node_collection_failed", "message": "timeout"},
            },
        ]
        results = parse_cluster_check_results(payload)
        self.assertEqual(len(results), 10)
        self.assertEqual(results[-1].target, "10.0.0.2")
        plan = self.service.build_fix_plan(results)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0].fix_id, "fix-enable-tcp-syncookies")
        self.assertEqual(plan[0].target, "10.0.0.2")

    def test_cluster_results_are_read_only_for_plan_fix(self) -> None:
        info = _healthy_cluster()
        with patch.object(self.service.cluster_detector, "detect", return_value=info):
            payload = self.service.check_cluster(self.config)
        results = parse_check_results(payload)
        self.assertEqual(len(results), 9)
        self.assertEqual(self.service.build_fix_plan(results), [])

    def test_minimal_integration_from_executor_to_plan_fix(self) -> None:
        segments = {
            "api_readyz": "ok",
            "api_livez": "ok",
            "api_version": json.dumps({"gitVersion": "v1.28.2"}),
            "nodes": "{}",
            "leases": json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": "kube-scheduler"},
                            "spec": {"holderIdentity": "master-1"},
                        },
                        {
                            "metadata": {"name": "kube-controller-manager"},
                            "spec": {"holderIdentity": "master-1"},
                        },
                    ]
                }
            ),
            "daemonsets": "{}",
            "pods": "{}",
            "events": "{}",
            "configmaps": "{}",
            "all_daemonsets": "{}",
        }
        raw_output = "\n".join(
            f"__DEVOPS_CLUSTER_GROUP_BEGIN__ {name}\n{body}\n"
            f"__DEVOPS_CLUSTER_GROUP_END__ {name}"
            for name, body in segments.items()
        )
        config = K8sClusterConfig(
            cluster_name="prod-main",
            entry_mode="direct_api",
            api_server="https://127.0.0.1:6443",
        )
        fake_result = CommandResult(
            command="collect",
            return_code=0,
            stdout=raw_output,
            stderr="",
            duration_ms=1,
        )
        with patch(
            "src.executors.local.LocalExecutor.run", return_value=fake_result
        ) as run_mock, patch.object(
            K8sClusterDetector, "build_collection_command", return_value="collect"
        ):
            payload = self.service.check_cluster(config)

        self.assertEqual(payload["entry_mode"], "direct_api")
        self.assertIn("nodes", payload["collection_errors"])
        self.assertIn("certificates", payload["collection_errors"])
        self.assertEqual(len(payload["results"]), 9)
        by_id = {item["check_id"]: item for item in payload["results"]}
        self.assertEqual(by_id["cluster.api_ready"]["status"], "pass")
        self.assertEqual(by_id["cluster.node_ready"]["status"], "error")
        self.assertEqual(by_id["cluster.node_ready"]["suggested_fix"], "unknown")
        self.assertEqual(self.service.build_fix_plan(parse_check_results(payload)), [])
        self.assertGreaterEqual(run_mock.call_count, 1)

    def test_invalid_thresholds_config_rejected(self) -> None:
        config = K8sClusterConfig(
            cluster_name="prod-main",
            thresholds={"disk_usage_percent": {"warn": 90, "fail": 80}},
        )
        with self.assertRaises(ConfigurationError):
            self.service.check_cluster(config)

    def test_thresholds_and_pod_cidr_propagate_to_cluster_and_nodes(self) -> None:
        info = _healthy_cluster()
        info.nodes = [{"name": "node-1", "internal_ip": "10.0.0.2", "ready": True}]
        config = K8sClusterConfig(
            cluster_name="prod-main",
            node_scope="all",
            node_ssh_template={"user": "root", "port": 22, "password": "node-pass"},
            thresholds={
                "disk_usage_percent": {"warn": 20, "fail": 80},
                "etcd_db_usage_percent": {"warn": 10, "fail": 95},
            },
        )
        node_payload = _node_collection_payload()
        node_payload["node_plugins"]["cni"]["pod_cidr"] = "10.245.0.0/16"
        with patch.object(
            self.service.cluster_detector, "detect", return_value=info
        ), patch(
            "src.core.service.build_executor",
            return_value=FakeNodeExecutor(node_payload),
        ):
            payload = self.service.check_cluster(config)

        cluster_results = {item["check_id"]: item for item in payload["results"]}
        self.assertEqual(
            cluster_results["cluster.etcd_health"]["details"]["thresholds"],
            {"warn": 10.0, "fail": 95.0},
        )
        node_results = {
            item["check_id"]: item
            for item in payload["nodes"][0]["check"]["results"]
        }
        self.assertEqual(
            node_results["resource.disk_usage"]["details"]["threshold"], 20.0
        )
        cni_result = node_results["k8s.cni_plugin_config"]
        self.assertEqual(cni_result["status"], "warn")
        self.assertEqual(cni_result["details"]["cluster_pod_cidr"], "10.244.0.0/16")
        self.assertEqual(cni_result["details"]["pod_cidr_check"], "mismatch")
        self.assertEqual(payload["summary"]["issue_nodes"], 1)


if __name__ == "__main__":
    unittest.main()
