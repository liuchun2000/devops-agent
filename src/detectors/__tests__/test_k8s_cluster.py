from __future__ import annotations

import json
import unittest

from src.core.exceptions import ConfigurationError
from src.core.models import (
    CommandResult,
    ExecutionMode,
    K8sClusterConfig,
    TargetConfig,
    TargetRole,
)
from src.detectors.k8s_cluster import K8sClusterDetector, resolve_entry_mode
from src.executors.base import BaseExecutor


class FakeClusterExecutor(BaseExecutor):
    def __init__(self, segments: dict[str, str]) -> None:
        self.segments = segments
        self.last_command = ""

    def run(self, command: str, timeout: int = 30) -> CommandResult:
        self.last_command = command
        body = "\n".join(
            f"__DEVOPS_CLUSTER_GROUP_BEGIN__ {name}\n{content}\n"
            f"__DEVOPS_CLUSTER_GROUP_END__ {name}"
            for name, content in self.segments.items()
        )
        return CommandResult(
            command=command,
            return_code=0,
            stdout=body,
            stderr="",
            duration_ms=1,
        )


def _master_config() -> K8sClusterConfig:
    return K8sClusterConfig(
        cluster_name="prod-main",
        entry_mode="master_ssh",
        api_server="https://10.0.0.2:6443",
        kubeconfig="/etc/kubernetes/admin.conf",
        master=TargetConfig(
            mode=ExecutionMode.SSH,
            host="10.0.0.2",
            user="root",
            role=TargetRole.K8S_NODE,
        ),
    )


def _direct_config() -> K8sClusterConfig:
    return K8sClusterConfig(
        cluster_name="prod-main",
        entry_mode="direct_api",
        api_server="https://10.0.0.2:6443",
        api_token_ref="env:K8S_API_TOKEN",
    )


def _segments() -> dict[str, str]:
    return {
        "api_readyz": "ok",
        "api_livez": "ok",
        "api_version": json.dumps({"gitVersion": "v1.28.2"}),
        "nodes": json.dumps(
            {
                "items": [
                    {
                        "metadata": {"name": "node-1"},
                        "spec": {"podCIDR": "10.244.0.0/24"},
                        "status": {
                            "addresses": [{"type": "InternalIP", "address": "10.0.0.2"}],
                            "conditions": [{"type": "Ready", "status": "True"}],
                            "nodeInfo": {
                                "kubeletVersion": "v1.28.1",
                                "osImage": "Ubuntu 22.04",
                                "containerRuntimeVersion": "containerd://1.7.0",
                            },
                        },
                    }
                ]
            }
        ),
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
        "daemonsets": json.dumps(
            {
                "items": [
                    {
                        "metadata": {"name": "kube-proxy"},
                        "status": {
                            "desiredNumberScheduled": 1,
                            "numberReady": 1,
                            "numberAvailable": 1,
                        },
                    }
                ]
            }
        ),
        "pods": json.dumps({"items": [{"status": {"phase": "Running"}}]}),
        "events": json.dumps(
            {
                "items": [
                    {
                        "type": "Warning",
                        "reason": "FailedScheduling",
                        "count": 2,
                        "message": "no nodes available",
                    },
                    {"type": "Normal", "reason": "Scheduled", "count": 5},
                ]
            }
        ),
        "configmaps": json.dumps(
            {
                "items": [
                    {
                        "data": {
                            "ClusterConfiguration": (
                                "podSubnet: 10.244.0.0/16\nserviceSubnet: 10.96.0.0/12"
                            )
                        }
                    }
                ]
            }
        ),
        "all_daemonsets": json.dumps(
            {
                "items": [
                    {
                        "metadata": {
                            "name": "kube-flannel-ds",
                            "namespace": "kube-system",
                        }
                    }
                ]
            }
        ),
        "etcd_status": json.dumps(
            [
                {
                    "Endpoint": "https://10.0.0.2:2379",
                    "Status": {"leader": 123, "dbSize": 1024},
                }
            ]
        ),
        "etcd_health": json.dumps(
            [{"Endpoint": "https://10.0.0.2:2379", "Health": True}]
        ),
        "manifests": (
            "--- kube-apiserver.yaml\n"
            "    --authorization-mode=Node,RBAC\n"
            "    --service-cluster-ip-range=10.96.0.0/12\n"
            "    --etcd-cafile=/etc/kubernetes/pki/etcd/ca.crt\n"
            "--- kube-etcd.yaml\n"
            "    --initial-cluster=master-1=https://10.0.0.2:2380\n"
            "    --peer-client-cert-auth=true\n"
            "    --client-cert-auth=true\n"
            "    --quota-backend-bytes=2147483648\n"
            "    --snapshot-count=10000\n"
        ),
        "certificates": "apiserver|Dec 31 00:00:00 2027 GMT",
        "master_env": "kvm",
    }


class K8sClusterDetectorTestCase(unittest.TestCase):
    def test_master_ssh_collects_all_groups(self) -> None:
        executor = FakeClusterExecutor(_segments())
        info = K8sClusterDetector().detect(_master_config(), executor)
        self.assertEqual(info.entry_mode, "master_ssh")
        self.assertEqual(info.environment_type, "vm")
        self.assertEqual(info.collection_errors, {})
        self.assertEqual(info.api_status["git_version"], "v1.28.2")
        self.assertEqual(info.nodes[0]["internal_ip"], "10.0.0.2")
        self.assertEqual(info.etcd["db_size"], 1024)
        self.assertEqual(info.etcd["db_quota"], 2147483648)
        self.assertEqual(info.certificates[0]["component"], "apiserver")
        self.assertEqual(info.networking["cni_plugin"], "kube-flannel-ds")
        self.assertEqual(info.events[0]["reason"], "FailedScheduling")
        self.assertIn("DEVOPS_CLUSTER_ENTRY_MODE=master_ssh", executor.last_command)
        self.assertNotIn("unused-in-test", executor.last_command)

    def test_direct_api_records_requires_master_ssh_groups(self) -> None:
        segments = _segments()
        for key in ("etcd_status", "etcd_health", "manifests", "certificates", "master_env"):
            segments.pop(key, None)
        executor = FakeClusterExecutor(segments)
        info = K8sClusterDetector().detect(_direct_config(), executor)
        self.assertEqual(info.entry_mode, "direct_api")
        self.assertEqual(info.environment_type, "unknown")
        self.assertEqual(info.collection_errors["certificates"], "requires_master_ssh")
        self.assertEqual(info.collection_errors["etcd"], "requires_master_ssh")
        self.assertEqual(
            info.collection_errors["control_plane.manifests"], "requires_master_ssh"
        )
        self.assertEqual(info.collection_errors["environment_type"], "requires_master_ssh")
        # API 侧采集组仍可用，不因 master 文件类采集失败而整体放弃。
        self.assertTrue(info.api_status["ready"])
        self.assertEqual(len(info.nodes), 1)
        self.assertEqual(info.workloads["pod_phases"], {"Running": 1})
        self.assertIn("DEVOPS_API_TOKEN_REF=env:K8S_API_TOKEN", executor.last_command)

    def test_single_group_failure_does_not_interrupt(self) -> None:
        segments = _segments()
        segments["nodes"] = json.dumps({"error": "connection refused"})
        executor = FakeClusterExecutor(segments)
        info = K8sClusterDetector().detect(_master_config(), executor)
        self.assertEqual(info.collection_errors["nodes"], "connection refused")
        self.assertEqual(info.nodes, [])
        self.assertTrue(info.api_status["ready"])
        self.assertEqual(len(info.workloads["daemonsets"]), 1)

    def test_missing_fields_recorded_without_crash(self) -> None:
        segments = _segments()
        segments["nodes"] = "{}"
        segments["daemonsets"] = "{}"
        executor = FakeClusterExecutor(segments)
        info = K8sClusterDetector().detect(_master_config(), executor)
        self.assertEqual(info.collection_errors["nodes"], "missing_field: items")
        self.assertIn("workloads", info.collection_errors)

    def test_entry_mode_resolution(self) -> None:
        self.assertEqual(resolve_entry_mode(K8sClusterConfig("auto-mode")), "direct_api")
        self.assertEqual(
            resolve_entry_mode(K8sClusterConfig("auto-master", master=_master_config().master)),
            "master_ssh",
        )
        with self.assertRaises(ConfigurationError):
            resolve_entry_mode(K8sClusterConfig("bad", entry_mode="master_ssh"))
        with self.assertRaises(ConfigurationError):
            resolve_entry_mode(K8sClusterConfig("bad-api", entry_mode="direct_api"))
        with self.assertRaises(ConfigurationError):
            resolve_entry_mode(K8sClusterConfig("bad-mode", entry_mode="unknown"))


if __name__ == "__main__":
    unittest.main()
