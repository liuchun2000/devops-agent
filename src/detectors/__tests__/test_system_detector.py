from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.core.models import CommandResult, ExecutionContext, ExecutionMode, TargetConfig, TargetRole
from src.detectors.system import SystemDetector, build_remote_collection_command, classify_environment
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
            "target_role": "host",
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
            detector = SystemDetector(Path(temp_dir) / "collect.sh")
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(temp_dir)
            )
            info = detector.detect(context, FakeExecutor(payload))
            self.assertEqual(info.os_type, "Linux")
            self.assertEqual(classify_environment(info), "vm")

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
            "target_role": "host",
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
            detector = SystemDetector(Path(temp_dir) / "collect.sh")
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.SSH), workspace=Path(temp_dir)
            )
            info = detector.detect(context, executor)
            self.assertEqual(info.hostname, "node-1")
            self.assertEqual(
                info.collection_errors["disk_usage_percent"], "df_or_awk_unavailable"
            )
            self.assertEqual(info.config_values["runtime.ulimit_nofile"], "65535")


if __name__ == "__main__":
    unittest.main()
