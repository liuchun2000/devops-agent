from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.physical.basic_checks import CPUUsageCheck, SysctlValueCheck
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


if __name__ == "__main__":
    unittest.main()
