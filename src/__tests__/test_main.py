from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from argparse import Namespace

from src.core.models import (
    CheckResult,
    CheckStatus,
    Severity,
    SuggestedFix,
    SuggestedFixStatus,
    TargetRole,
)
from src.core.service import AgentService
from src.main import build_target_config


class MainFlowTestCase(unittest.TestCase):
    def test_build_fix_plan(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "oplog").mkdir()
            (workspace / "experience").mkdir()
            for name in ("physical.exp", "vm.exp", "k8s.exp"):
                (workspace / "experience" / name).write_text("", encoding="utf-8")
            (workspace / "src/shell").mkdir(parents=True)
            service = AgentService(workspace)
            result = CheckResult(
                target="localhost",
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
                can_auto_fix=True,
            )
            plan = service.build_fix_plan([result])
            self.assertEqual(len(plan), 1)
            self.assertEqual(plan[0].fix_id, "fix-enable-tcp-syncookies")

    def test_build_target_config_with_k8s_role(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            args = Namespace(
                connection_file=None,
                mode="ssh",
                target="10.0.0.1",
                user="root",
                port=22,
                password="secret",
                target_role="k8s-node",
            )
            target = build_target_config(args, Path(temp_dir))
            self.assertEqual(target.role, TargetRole.K8S_NODE)


if __name__ == "__main__":
    unittest.main()
