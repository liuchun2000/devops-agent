from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.thresholds import (
    DEFAULT_THRESHOLDS,
    resolve_thresholds,
    threshold_value,
)
from src.checks.tool_whitelist import build_tool_confirmation, tool_missing_hint
from src.core.exceptions import ConfigurationError
from src.core.models import ExecutionContext, ExecutionMode, SystemInfo, TargetConfig


def _system_info(tools: dict | None = None) -> SystemInfo:
    return SystemInfo(
        hostname="node-1",
        os_type="Linux",
        os_version="Ubuntu 22.04",
        kernel_version="5.15.0",
        virtualization_type="physical",
        target_role="physical",
        cpu_usage_percent=10.0,
        memory_usage_percent=20.0,
        disk_usage_percent=30.0,
        network_default_interface="eth0",
        network_rx_bytes=1,
        network_tx_bytes=2,
        sysctl={},
        tools=tools or {},
    )


class ThresholdsTestCase(unittest.TestCase):
    def test_resolve_defaults_returns_full_copy(self) -> None:
        resolved = resolve_thresholds(None)
        self.assertEqual(resolved, DEFAULT_THRESHOLDS)
        resolved["disk_usage_percent"]["warn"] = 1.0
        self.assertEqual(DEFAULT_THRESHOLDS["disk_usage_percent"]["warn"], 85.0)

    def test_resolve_overrides_merges_with_defaults(self) -> None:
        resolved = resolve_thresholds(
            {"disk_usage_percent": {"warn": 70, "fail": 80}}
        )
        self.assertEqual(resolved["disk_usage_percent"], {"warn": 70.0, "fail": 80.0})
        self.assertEqual(resolved["etcd_db_usage_percent"], DEFAULT_THRESHOLDS["etcd_db_usage_percent"])

    def test_resolve_rejects_invalid_overrides(self) -> None:
        with self.assertRaises(ConfigurationError):
            resolve_thresholds({"unknown_key": {"warn": 1, "fail": 2}})
        with self.assertRaises(ConfigurationError):
            resolve_thresholds({"disk_usage_percent": {"warn": 90, "fail": 80}})
        with self.assertRaises(ConfigurationError):
            resolve_thresholds({"disk_usage_percent": {"warn": 70}})
        with self.assertRaises(ConfigurationError):
            resolve_thresholds({"disk_usage_percent": {"warn": "bad", "fail": 90}})

    def test_threshold_value_uses_context_override_or_default(self) -> None:
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(".")
        )
        self.assertEqual(
            threshold_value(context, "disk_usage_percent", "warn", 85.0), 85.0
        )
        context.thresholds = resolve_thresholds(
            {"disk_usage_percent": {"warn": 60, "fail": 70}}
        )
        self.assertEqual(
            threshold_value(context, "disk_usage_percent", "warn", 85.0), 60.0
        )
        self.assertEqual(
            threshold_value(context, "disk_usage_percent", "fail", 90.0), 70.0
        )

    def test_tool_confirmation_only_reports_status_in_stage_three(self) -> None:
        info = _system_info({"smartctl": False, "ethtool": True})
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL),
            workspace=Path("."),
            tool_whitelist={"smartctl": True},
        )
        confirmation = build_tool_confirmation(context, info, ("smartctl", "dmidecode"))
        self.assertEqual(confirmation["missing_tools"], ["smartctl", "dmidecode"])
        self.assertTrue(confirmation["tool_whitelist"]["smartctl"]["confirmed"])
        self.assertFalse(confirmation["tool_whitelist"]["dmidecode"]["confirmed"])
        self.assertEqual(
            confirmation["tool_whitelist"]["smartctl"]["config_key"],
            "tool_whitelist.smartctl",
        )
        self.assertEqual(confirmation["install_policy"], "stage3_detect_only")
        hint = tool_missing_hint(confirmation)
        self.assertIn("已确认", hint)
        self.assertIn("不自动安装", hint)
        self.assertIn("tool_whitelist.dmidecode=true", hint)


if __name__ == "__main__":
    unittest.main()
