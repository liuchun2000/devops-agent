from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.physical.basic_checks import (
    CPUUsageCheck,
    DefaultInterfaceCheck,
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


if __name__ == "__main__":
    unittest.main()
