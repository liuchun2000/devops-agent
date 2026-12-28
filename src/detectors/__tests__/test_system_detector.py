from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.core.exceptions import ConfigurationError
from src.core.models import (
    CommandResult,
    ExecutionContext,
    ExecutionMode,
    SystemInfo,
    TargetConfig,
    TargetRole,
)
from src.detectors.system import (
    DEFAULT_COLLECTION_SCRIPT,
    SystemDetector,
    build_remote_collection_command,
    classify_environment,
)
from src.executors.base import BaseExecutor


class FakeExecutor(BaseExecutor):
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.stdout_override: str | None = None

    def run(self, command: str, timeout: int = 30) -> CommandResult:
        return CommandResult(
            command=command,
            return_code=0,
            stdout=self.stdout_override or json.dumps(self.payload),
            stderr="",
            duration_ms=1,
        )


class SystemDetectorTestCase(unittest.TestCase):
    def test_detect_linux_system(self) -> None:
        payload = {
            "hostname": "node-1",
            "os_type": "Linux",
            "os_version": "Ubuntu 22.04",
            "kernel_version": "5.15.0",
            "virtualization_type": "kvm",
            "target_role": "vm",
            "cpu_usage_percent": 10,
            "memory_usage_percent": 20,
            "disk_usage_percent": 30,
            "network_default_interface": "eth0",
            "network_rx_bytes": 1,
            "network_tx_bytes": 2,
            "sysctl": {
                "net.ipv4.tcp_syncookies": "1",
                "net.ipv4.ip_forward": "0",
            },
            "config_values": {"runtime.ulimit_nofile": "65535"},
            "vm_insights": {"numa_enabled": "true"},
            "collection_errors": {},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(temp_dir)
            )
            info = detector.detect(context, FakeExecutor(payload))
            self.assertEqual(info.os_type, "Linux")
            self.assertEqual(classify_environment(info), "vm")

    def test_detect_parses_stage_three_facts_and_tolerates_missing_fields(self) -> None:
        minimal = {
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
            "sysctl": {},
            "config_values": {},
            "vm_insights": {},
            "collection_errors": {},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(temp_dir)
            )
            legacy = detector.detect(context, FakeExecutor(minimal))
            self.assertEqual(legacy.node_plugins, {})
            self.assertEqual(legacy.gpu, {})
            self.assertEqual(legacy.network_link, {})
            self.assertEqual(legacy.network_bandwidth, {})
            self.assertEqual(legacy.hardware, {})
            self.assertEqual(legacy.tools, {})
            self.assertEqual(legacy.collection_errors, {})

            extended = dict(minimal)
            extended.update(
                {
                    "node_plugins": {
                        "cni": {"plugin": "flannel"},
                        "cri": {"runtime": "containerd"},
                        "kubelet": {"cgroup_driver": "systemd"},
                    },
                    "gpu": {"present": True, "devices": [{"index": 0}]},
                    "network_link": {"interface": "eth0", "available": True},
                    "network_bandwidth": {"interface": "eth0", "utilization_percent": 10.0},
                    "hardware": {"inventory": {"available": True}},
                    "tools": {"smartctl": False, "ethtool": True},
                }
            )
            info = detector.detect(context, FakeExecutor(extended))
            self.assertEqual(info.node_plugins["cni"]["plugin"], "flannel")
            self.assertTrue(info.gpu["present"])
            self.assertEqual(info.network_link["interface"], "eth0")
            self.assertEqual(info.network_bandwidth["utilization_percent"], 10.0)
            self.assertTrue(info.hardware["inventory"]["available"])
            self.assertEqual(info.tools, {"smartctl": False, "ethtool": True})
            self.assertEqual(info.collection_errors, {})

            invalid = dict(minimal)
            invalid["gpu"] = ["not-a-dict"]
            invalid_info = detector.detect(context, FakeExecutor(invalid))
            self.assertEqual(invalid_info.gpu, {})
            self.assertEqual(invalid_info.collection_errors.get("gpu"), "invalid_value")

    def test_build_remote_collection_command(self) -> None:
        command = build_remote_collection_command(TargetRole.K8S_NODE)
        self.assertIn("bash <<\"__DEVOPS_AGENT_REMOTE__\"", command)
        self.assertIn("net.ipv4.tcp_syncookies", command)
        self.assertIn("collection_errors", command)
        self.assertIn('DEVOPS_TARGET_ROLE="k8s-node"', command)
        self.assertIn("net.netfilter.nf_conntrack_tcp_be_liberal", command)

    def test_detect_can_extract_json_from_mixed_stdout(self) -> None:
        payload = {
            "hostname": "node-1",
            "os_type": "Linux",
            "os_version": "Ubuntu 22.04",
            "kernel_version": "5.15.0",
            "virtualization_type": "physical",
            "target_role": "physical",
            "cpu_usage_percent": 10,
            "memory_usage_percent": 20,
            "disk_usage_percent": 30,
            "network_default_interface": "eth0",
            "network_rx_bytes": 1,
            "network_tx_bytes": 2,
            "sysctl": {
                "net.ipv4.tcp_syncookies": "1",
                "net.ipv4.ip_forward": "0",
            },
            "config_values": {"runtime.ulimit_nofile": "65535"},
            "vm_insights": {},
            "collection_errors": {"disk_usage_percent": "df_or_awk_unavailable"},
        }
        executor = FakeExecutor(payload)
        executor.stdout_override = (
            "spawn ssh -tt -o StrictHostKeyChecking=no host\\n"
            "root@host's password: \\n"
            f"{json.dumps(payload)}\\n"
            "Connection to host closed.\\n"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.SSH), workspace=Path(temp_dir)
            )
            info = detector.detect(context, executor)
            self.assertEqual(info.hostname, "node-1")
            self.assertEqual(
                info.collection_errors["disk_usage_percent"], "df_or_awk_unavailable"
            )
            self.assertEqual(info.config_values["runtime.ulimit_nofile"], "65535")

    def test_local_and_remote_share_collection_script(self) -> None:
        detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
        for role in TargetRole:
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.LOCAL, role=role),
                workspace=Path("."),
            )
            command = detector._build_collection_command(context)
            self.assertIn(f"DEVOPS_TARGET_ROLE={role.value}", command)
            self.assertIn(str(DEFAULT_COLLECTION_SCRIPT), command)

        remote = build_remote_collection_command(
            TargetRole.K8S_NODE, DEFAULT_COLLECTION_SCRIPT
        )
        script_body = DEFAULT_COLLECTION_SCRIPT.read_text(encoding="utf-8").rstrip()
        self.assertIn(script_body, remote)
        self.assertIn('DEVOPS_TARGET_ROLE="k8s-node"', remote)

    def test_build_remote_collection_command_missing_script(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(ConfigurationError):
                build_remote_collection_command(
                    TargetRole.PHYSICAL, Path(temp_dir) / "missing.sh"
                )

    def test_detect_records_collection_errors_for_missing_fields(self) -> None:
        payload = {"os_type": "Linux", "cpu_usage_percent": "invalid", "sysctl": "invalid"}
        detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.SSH, role=TargetRole.VM),
            workspace=Path("."),
        )
        info = detector.detect(context, FakeExecutor(payload))
        self.assertEqual(info.hostname, "unknown")
        self.assertEqual(info.cpu_usage_percent, 0.0)
        self.assertEqual(info.collection_errors["hostname"], "missing_field")
        self.assertEqual(info.collection_errors["cpu_usage_percent"], "invalid_value")
        self.assertEqual(info.collection_errors["sysctl"], "invalid_value")
        self.assertEqual(info.target_role, "vm")

    def test_classify_environment_supports_wide_virtualization_types(self) -> None:
        for virt in ("kvm", "xen", "microsoft", "lxc", "proxmox", "parallels"):
            info = _make_system_info(virtualization_type=virt)
            self.assertEqual(classify_environment(info), "vm")
        for virt in ("physical", "none", "unknown", ""):
            info = _make_system_info(virtualization_type=virt)
            self.assertEqual(classify_environment(info), "physical")

    def test_detect_normalizes_os_profile_and_parses_partitions(self) -> None:
        payload = _base_payload()
        payload["config_values"] = {
            "os_release_id": "ubuntu",
            "os_release_version_id": "22.04",
            "os_release_id_like": "debian",
        }
        payload["partitions"] = [
            {
                "mountpoint": "/",
                "device": "/dev/sda1",
                "fstype": "ext4",
                "used_percent": 30,
                "inode_used_percent": 10,
                "disk_type": "ssd",
                "virtual": False,
            }
        ]
        detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(".")
        )
        info = detector.detect(context, FakeExecutor(payload))
        self.assertEqual(info.os_profile["os_family"], "debian")
        self.assertEqual(info.os_profile["os_profile"], "ubuntu")
        self.assertEqual(info.os_profile["package_manager"], "apt-get")
        self.assertEqual(len(info.partitions), 1)
        self.assertEqual(info.partitions[0]["mountpoint"], "/")
        self.assertNotIn("os_profile", info.collection_errors)

    def test_detect_records_unsupported_os_profile_and_invalid_partitions(self) -> None:
        payload = _base_payload()
        payload["config_values"] = {
            "os_release_id": "rhel",
            "os_release_version_id": "8.9",
            "os_release_id_like": "fedora",
        }
        payload["partitions"] = "invalid"
        detector = SystemDetector(DEFAULT_COLLECTION_SCRIPT)
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(".")
        )
        info = detector.detect(context, FakeExecutor(payload))
        self.assertEqual(info.collection_errors["os_profile"], "unsupported_os")
        self.assertEqual(info.collection_errors["partitions"], "invalid_value")
        self.assertEqual(info.partitions, [])
        self.assertFalse(info.os_profile["supported"])


def _base_payload() -> dict:
    return {
        "hostname": "node-1",
        "os_type": "Linux",
        "os_version": "Ubuntu 22.04",
        "kernel_version": "5.15.0",
        "virtualization_type": "physical",
        "target_role": "physical",
        "cpu_usage_percent": 10,
        "memory_usage_percent": 20,
        "disk_usage_percent": 30,
        "network_default_interface": "eth0",
        "network_rx_bytes": 1,
        "network_tx_bytes": 2,
        "sysctl": {"net.ipv4.tcp_syncookies": "1"},
        "config_values": {},
        "vm_insights": {},
        "collection_errors": {},
    }


def _make_system_info(virtualization_type: str) -> SystemInfo:
    return SystemInfo(
        hostname="node-1",
        os_type="Linux",
        os_version="Ubuntu 22.04",
        kernel_version="5.15.0",
        virtualization_type=virtualization_type,
        target_role="physical",
        cpu_usage_percent=10.0,
        memory_usage_percent=20.0,
        disk_usage_percent=30.0,
        network_default_interface="eth0",
        network_rx_bytes=1,
        network_tx_bytes=2,
        sysctl={},
    )


if __name__ == "__main__":
    unittest.main()
