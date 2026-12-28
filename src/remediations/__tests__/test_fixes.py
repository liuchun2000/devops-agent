from __future__ import annotations

import unittest

from src.core.models import (
    CheckResult,
    CheckStatus,
    Severity,
    SuggestedFix,
    SuggestedFixStatus,
)
from src.remediations.fixes import (
    SYSCTL_PERSIST_FILE,
    REMEDIATIONS,
    build_fix_plan_item,
)


class FixesTestCase(unittest.TestCase):
    def test_sysctl_fixes_apply_and_persist(self) -> None:
        self.assertEqual(len(REMEDIATIONS), 2)
        for key, definition in REMEDIATIONS.items():
            with self.subTest(key=key):
                self.assertIn(f"sysctl -w {key}=", definition.command)
                self.assertIn(SYSCTL_PERSIST_FILE, definition.command)
                self.assertIn("/etc/sysctl.conf", definition.command)
                self.assertLess(
                    definition.command.index("sysctl -w"),
                    definition.command.index(SYSCTL_PERSIST_FILE),
                )
                self.assertIn("重启后保留", definition.effect)

    def test_build_fix_plan_item_uses_persistent_command(self) -> None:
        result = CheckResult(
            target="10.0.0.2",
            environment_type="physical",
            check_id="kernel.tcp_syncookies",
            status=CheckStatus.FAIL,
            severity=Severity.WARNING,
            summary="检查 TCP SYN cookies 是否启用",
            details={
                "setting_key": "net.ipv4.tcp_syncookies",
                "expected": "1",
                "actual": "0",
            },
            suggested_fix=SuggestedFixStatus.TRUE,
            suggested_fix_details=SuggestedFix(
                fix_id="fix-kernel.tcp_syncookies",
                description="调整参数",
                command_preview="sysctl -w net.ipv4.tcp_syncookies=1",
                effect="立即生效",
                impact="低风险",
                can_auto_fix=True,
            ),
        )
        plan_item = build_fix_plan_item(result)
        self.assertIsNotNone(plan_item)
        assert plan_item is not None
        self.assertEqual(plan_item.command, REMEDIATIONS["net.ipv4.tcp_syncookies"].command)
        self.assertEqual(plan_item.target, "10.0.0.2")

    def test_build_fix_plan_item_skips_unknown_and_undefined(self) -> None:
        base = CheckResult(
            target="localhost",
            environment_type="physical",
            check_id="kernel.tcp_syncookies",
            status=CheckStatus.ERROR,
            severity=Severity.ERROR,
            summary="检查",
            details={"setting_key": "net.ipv4.tcp_syncookies"},
            suggested_fix=SuggestedFixStatus.UNKNOWN,
            suggested_fix_details=SuggestedFix(
                fix_id="fix-kernel.tcp_syncookies",
                description="调整参数",
                command_preview="sysctl -w net.ipv4.tcp_syncookies=1",
                effect="立即生效",
                impact="低风险",
                can_auto_fix=True,
            ),
        )
        self.assertIsNone(build_fix_plan_item(base))
        base.details["setting_key"] = "net.core.somaxconn"
        base.suggested_fix = SuggestedFixStatus.TRUE
        self.assertIsNone(build_fix_plan_item(base))


if __name__ == "__main__":
    unittest.main()
