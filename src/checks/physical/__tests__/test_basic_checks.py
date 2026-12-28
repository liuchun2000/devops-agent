from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.physical.basic_checks import (
    CPUUsageCheck,
    DefaultInterfaceCheck,
    DiskUsageCheck,
    PartitionUsageCheck,
    SysctlValueCheck,
)
from src.core.models import (
    CheckStatus,
    ExecutionContext,
    ExecutionMode,
    SuggestedFixStatus,
    TargetConfig,
    SystemInfo,
)


class BasicChecksTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(".")
        )
        self.system_info = SystemInfo(
            hostname="localhost",
            os_type="Linux",
            os_version="Ubuntu",
            kernel_version="5.15",
            virtualization_type="physical",
            target_role="physical",
            cpu_usage_percent=95.0,
            memory_usage_percent=50.0,
            disk_usage_percent=30.0,
            network_default_interface="eth0",
            network_rx_bytes=1,
            network_tx_bytes=1,
            sysctl={
                "net.ipv4.tcp_syncookies": "0",
                "net.ipv4.ip_forward": "0",
            },
        )

    def test_cpu_check_fail(self) -> None:
        result = CPUUsageCheck().run(self.context, self.system_info)
        self.assertEqual(result.status, CheckStatus.FAIL)

    def test_sysctl_check_produces_fix(self) -> None:
        result = SysctlValueCheck(
            check_id="kernel.tcp_syncookies",
            setting_key="net.ipv4.tcp_syncookies",
            expected_value="1",
            description="检查",
            impact="低风险",
        ).run(self.context, self.system_info)
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertTrue(result.can_auto_fix)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.TRUE)
        self.assertIsNotNone(result.suggested_fix_details)

    def test_collection_failure_returns_error_status(self) -> None:
        self.system_info.collection_errors = {
            "cpu_usage_percent": "top_or_awk_unavailable",
            "network_default_interface": "ip_route_unavailable",
        }
        cpu_result = CPUUsageCheck().run(self.context, self.system_info)
        self.assertEqual(cpu_result.status, CheckStatus.ERROR)
        self.assertEqual(cpu_result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(
            cpu_result.details["collection_error"], "top_or_awk_unavailable"
        )

        interface_result = DefaultInterfaceCheck().run(self.context, self.system_info)
        self.assertEqual(interface_result.status, CheckStatus.ERROR)
        self.assertEqual(interface_result.suggested_fix, SuggestedFixStatus.UNKNOWN)

    def test_sysctl_unknown_value_does_not_suggest_fix(self) -> None:
        self.system_info.sysctl["net.ipv4.tcp_syncookies"] = "unknown"
        result = SysctlValueCheck(
            check_id="kernel.tcp_syncookies",
            setting_key="net.ipv4.tcp_syncookies",
            expected_value="1",
            description="检查 TCP SYN cookies 是否启用",
            impact="低风险",
        ).run(self.context, self.system_info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(result.details["collection_error"], "sysctl_unavailable")

    def test_environment_type_follows_detected_virtualization(self) -> None:
        self.system_info.virtualization_type = "kvm"
        self.system_info.target_role = "k8s-node"
        result = CPUUsageCheck().run(self.context, self.system_info)
        self.assertEqual(result.environment_type, "vm")

    def test_partition_usage_pass_when_all_partitions_healthy(self) -> None:
        self.system_info.partitions = [
            {
                "mountpoint": "/",
                "device": "/dev/sda1",
                "fstype": "ext4",
                "used_percent": 30,
                "inode_used_percent": 10,
                "disk_type": "ssd",
                "virtual": False,
            },
            {
                "mountpoint": "/run",
                "device": "tmpfs",
                "fstype": "tmpfs",
                "used_percent": 99,
                "inode_used_percent": 99,
                "disk_type": "unknown",
                "virtual": True,
            },
        ]
        result = PartitionUsageCheck().run(self.context, self.system_info)
        self.assertEqual(result.status, CheckStatus.PASS)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.FALSE)
        self.assertFalse(result.can_auto_fix)
        self.assertEqual(result.details["abnormal_partitions"], [])
        self.assertEqual(len(result.details["partitions"]), 1)

    def test_partition_usage_warn_and_fail_thresholds(self) -> None:
        self.system_info.partitions = [
            {
                "mountpoint": "/",
                "device": "/dev/sda1",
                "fstype": "ext4",
                "used_percent": 30,
                "inode_used_percent": 87,
                "disk_type": "ssd",
                "virtual": False,
            },
            {
                "mountpoint": "/data",
                "device": "/dev/sda2",
                "fstype": "xfs",
                "used_percent": 88,
                "inode_used_percent": 10,
                "disk_type": "ssd",
                "virtual": False,
            },
            {
                "mountpoint": "/var/lib",
                "device": "/dev/sdb1",
                "fstype": "xfs",
                "used_percent": 92,
                "inode_used_percent": 10,
                "disk_type": "hdd",
                "virtual": False,
            },
        ]
        result = PartitionUsageCheck().run(self.context, self.system_info)
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.FALSE)
        statuses = {
            item["mountpoint"]: item["status"]
            for item in result.details["abnormal_partitions"]
        }
        self.assertEqual(statuses, {"/": "warn", "/data": "warn", "/var/lib": "fail"})
        self.assertEqual(
            result.details["threshold"],
            {"warn": 85.0, "fail": 90.0, "inode_warn": 85.0},
        )

    def test_partition_usage_collection_error_returns_unknown(self) -> None:
        self.system_info.collection_errors = {"partitions": "df_or_awk_unavailable"}
        result = PartitionUsageCheck().run(self.context, self.system_info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(
            result.details["collection_error"], "df_or_awk_unavailable"
        )

        self.system_info.collection_errors = {}
        self.system_info.partitions = []
        empty_result = PartitionUsageCheck().run(self.context, self.system_info)
        self.assertEqual(empty_result.status, CheckStatus.ERROR)
        self.assertEqual(
            empty_result.details["collection_error"], "partitions_unavailable"
        )

    def test_disk_threshold_override_applies_to_disk_and_partitions(self) -> None:
        self.context.thresholds = {"disk_usage_percent": {"warn": 20.0, "fail": 25.0}}
        self.system_info.disk_usage_percent = 22.0
        disk_result = DiskUsageCheck().run(self.context, self.system_info)
        self.assertEqual(disk_result.status, CheckStatus.FAIL)
        self.assertEqual(disk_result.details["threshold"], 20.0)

        self.system_info.partitions = [
            {
                "mountpoint": "/data",
                "device": "/dev/sda2",
                "fstype": "xfs",
                "used_percent": 22,
                "inode_used_percent": 5,
                "disk_type": "ssd",
                "virtual": False,
            }
        ]
        partition_result = PartitionUsageCheck().run(self.context, self.system_info)
        self.assertEqual(partition_result.status, CheckStatus.WARN)
        self.assertEqual(
            partition_result.details["threshold"],
            {"warn": 20.0, "fail": 25.0, "inode_warn": 20.0},
        )


if __name__ == "__main__":
    unittest.main()
