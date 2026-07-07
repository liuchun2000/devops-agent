from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.core.exceptions import FixPlanError
from src.core.models import ExecutionContext, ExecutionMode, FixPlanItem, TargetConfig
from src.core.service import AgentService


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


if __name__ == "__main__":
    unittest.main()
