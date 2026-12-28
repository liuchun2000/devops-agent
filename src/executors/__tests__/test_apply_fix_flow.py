from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.core.exceptions import FixPlanError
from src.core.models import (
    CommandResult,
    ExecutionContext,
    ExecutionMode,
    FixPlanItem,
    TargetConfig,
)
from src.core.service import AgentService
from src.remediations.fixes import REMEDIATIONS


class ApplyFixFlowTestCase(unittest.TestCase):
    def test_apply_fix_requires_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "oplog").mkdir()
            (workspace / "experience").mkdir()
            for name in ("physical.exp", "vm.exp", "k8s.exp"):
                (workspace / "experience" / name).write_text("", encoding="utf-8")
            (workspace / "src/shell").mkdir(parents=True)
            service = AgentService(workspace)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=workspace
            )
            with self.assertRaises(FixPlanError):
                service.apply_fix(
                    context,
                    [
                        FixPlanItem(
                            fix_id="x",
                            check_id="y",
                            target="localhost",
                            command="true",
                            effect="ok",
                            impact="low",
                            failure_handling="stop",
                        )
                    ],
                    confirm=False,
                )

    def test_apply_fix_logs_risk_backup_and_rollback_without_password(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "oplog").mkdir()
            (workspace / "experience").mkdir()
            for name in ("physical.exp", "vm.exp", "k8s.exp"):
                (workspace / "experience" / name).write_text("", encoding="utf-8")
            (workspace / "src/shell").mkdir(parents=True)
            service = AgentService(workspace)
            context = ExecutionContext(
                target=TargetConfig(
                    mode=ExecutionMode.SSH,
                    host="10.0.0.2",
                    user="root",
                    password="rootpass",
                ),
                workspace=workspace,
            )
            item = FixPlanItem(
                fix_id="fix-enable-tcp-syncookies",
                check_id="kernel.tcp_syncookies",
                target="10.0.0.2",
                command=REMEDIATIONS["net.ipv4.tcp_syncookies"].command,
                effect="启用 SYN cookies",
                impact="低风险",
                failure_handling="停止",
                risk_level="low",
                backup_files=["/etc/sysctl.conf"],
                rollback_command="sudo sh -c 'true'",
            )
            fake_result = CommandResult(
                command="TARGET_PASSWORD=rootpass expect ssh_expect.exp",
                return_code=0,
                stdout="ok",
                stderr="",
                duration_ms=1,
            )
            with mock.patch("src.core.service.build_executor") as build_executor:
                build_executor.return_value.run.return_value = fake_result
                results = service.apply_fix(context, [item], confirm=True)
            self.assertTrue(results[0].success)
            log_files = list((workspace / "oplog").glob("modify-fix-*.log"))
            self.assertEqual(len(log_files), 1)
            log_text = log_files[0].read_text(encoding="utf-8")
            self.assertNotIn("rootpass", log_text)
            log = json.loads(log_text)
            self.assertEqual(log["risk_level"], "low")
            self.assertEqual(log["backup_files"], ["/etc/sysctl.conf"])
            self.assertEqual(log["rollback_command"], "sudo sh -c 'true'")

    def test_apply_fix_failure_still_raises_after_refactor(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "oplog").mkdir()
            (workspace / "experience").mkdir()
            for name in ("physical.exp",):
                (workspace / "experience" / name).write_text("", encoding="utf-8")
            service = AgentService(workspace)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.SSH, host="10.0.0.2"),
                workspace=workspace,
            )
            item = FixPlanItem(
                fix_id="fix-enable-tcp-syncookies",
                check_id="kernel.tcp_syncookies",
                target="10.0.0.2",
                command=REMEDIATIONS["net.ipv4.tcp_syncookies"].command,
                effect="启用 SYN cookies",
                impact="低风险",
                failure_handling="停止",
                risk_level="low",
            )
            failed = CommandResult(
                command="ssh", return_code=1, stdout="", stderr="failed", duration_ms=1
            )
            with mock.patch("src.core.service.build_executor") as build_executor:
                build_executor.return_value.run.return_value = failed
                with self.assertRaises(FixPlanError):
                    service.apply_fix(context, [item], confirm=True)
            self.assertEqual(
                len(list((workspace / "oplog").glob("modify-fix-*.log"))), 1
            )

    def test_apply_fix_node_returns_failed_item_without_raising(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "oplog").mkdir()
            (workspace / "experience").mkdir()
            (workspace / "experience" / "physical.exp").write_text("", encoding="utf-8")
            service = AgentService(workspace)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.SSH, host="10.0.0.2"),
                workspace=workspace,
            )
            items = [
                FixPlanItem(
                    fix_id="fix-enable-tcp-syncookies",
                    check_id="kernel.tcp_syncookies",
                    target="10.0.0.2",
                    command=REMEDIATIONS["net.ipv4.tcp_syncookies"].command,
                    effect="启用 SYN cookies",
                    impact="低风险",
                    failure_handling="停止",
                    risk_level="low",
                ),
                FixPlanItem(
                    fix_id="fix-enable-conntrack-tcp-be-liberal",
                    check_id="k8s.conntrack_tcp_be_liberal",
                    target="10.0.0.2",
                    command=REMEDIATIONS[
                        "net.netfilter.nf_conntrack_tcp_be_liberal"
                    ].command,
                    effect="启用 conntrack 放行乱序包",
                    impact="低风险",
                    failure_handling="停止",
                    risk_level="low",
                ),
            ]
            failed = CommandResult(
                command="ssh", return_code=1, stdout="", stderr="failed", duration_ms=1
            )
            with mock.patch("src.core.service.build_executor") as build_executor:
                build_executor.return_value.run.return_value = failed
                results = service.apply_fix_node(context, items)
            # 首项失败即停止，不执行后续项，也不向调用方抛异常。
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0].success)
            self.assertEqual(build_executor.return_value.run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
