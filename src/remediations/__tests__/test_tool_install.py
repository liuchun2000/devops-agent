from __future__ import annotations

import unittest

from src.remediations.command_policy import CommandPolicy
from src.remediations.tool_install import (
    AUTO_INSTALL_TOOLS,
    MANUAL_INSTALL_TOOLS,
    build_tool_install_command,
    tool_install_skip_reason,
)


class ToolInstallTestCase(unittest.TestCase):
    def test_build_install_command_for_supported_package_managers(self) -> None:
        self.assertEqual(
            build_tool_install_command("ethtool", "apt-get"),
            "sudo apt-get install -y ethtool",
        )
        self.assertEqual(
            build_tool_install_command("smartctl", "yum"),
            "sudo yum install -y smartmontools",
        )
        self.assertEqual(
            build_tool_install_command("ipmitool", "dnf"),
            "sudo dnf install -y ipmitool",
        )
        self.assertIsNone(build_tool_install_command("ethtool", "unknown"))
        self.assertIsNone(build_tool_install_command("nvidia-smi", "apt-get"))

    def test_manual_and_unknown_tools_are_never_auto_installed(self) -> None:
        self.assertEqual(set(MANUAL_INSTALL_TOOLS), {"nvidia-smi", "rocm-smi"})
        self.assertNotIn("nvidia-smi", AUTO_INSTALL_TOOLS)
        self.assertEqual(
            tool_install_skip_reason("nvidia-smi", True, "apt-get"),
            "manual_install_required",
        )
        self.assertEqual(
            tool_install_skip_reason("ethtool", False, "apt-get"), "not_confirmed"
        )
        self.assertEqual(
            tool_install_skip_reason("ethtool", True, "unknown"),
            "unsupported_package_manager",
        )
        self.assertIsNone(tool_install_skip_reason("ethtool", True, "apt-get"))

    def test_policy_allows_generated_install_commands_only_exactly(self) -> None:
        policy = CommandPolicy()
        for tool in AUTO_INSTALL_TOOLS:
            for manager in ("apt-get", "yum", "dnf"):
                command = build_tool_install_command(tool, manager)
                with self.subTest(command=command):
                    self.assertTrue(policy.check(command).allowed)
        self.assertEqual(
            policy.check("sudo apt-get install -y ethtool && echo done").rule_id,
            "allowlist-denied",
        )
        self.assertEqual(
            policy.check("sudo apt-get install -y curl").rule_id,
            "allowlist-denied",
        )


if __name__ == "__main__":
    unittest.main()
