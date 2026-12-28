from __future__ import annotations

import unittest
from unittest.mock import patch

from src.core.models import CommandResult, ExecutionMode, SSHHopConfig, TargetConfig
from src.executors.local import LocalExecutor
from src.executors.ssh import SSHExecutor


class ExecutorTestCase(unittest.TestCase):
    def test_local_executor(self) -> None:
        result = LocalExecutor().run("printf test", timeout=5)
        self.assertEqual(result.return_code, 0)
        self.assertEqual(result.stdout, "test")

    def test_ssh_command_with_jump_host(self) -> None:
        target = TargetConfig(
            mode=ExecutionMode.SSH,
            host="10.0.0.2",
            user="root",
            port=22,
            password="rootpass",
            jump_host=SSHHopConfig(host="10.0.0.1", user="jump", port=2222),
        )
        target.jump_host.password = "jumppass"
        executor = SSHExecutor(target)
        command = executor._build_ssh_command("uname -a")
        self.assertIn("TARGET_HOST=10.0.0.2", command)
        self.assertIn("TARGET_PASSWORD=rootpass", command)
        self.assertIn("USE_JUMP=1", command)
        self.assertIn("JUMP_PASSWORD=jumppass", command)

    @patch("src.executors.local.LocalExecutor.run")
    def test_ssh_executor_run_wraps_expect_command(self, mock_run) -> None:
        mock_run.return_value = CommandResult(
            command="expect ssh_expect.exp",
            return_code=0,
            stdout="ok",
            stderr="",
            duration_ms=1,
        )
        target = TargetConfig(
            mode=ExecutionMode.SSH,
            host="10.0.0.2",
            user="root",
            password="rootpass",
        )
        executor = SSHExecutor(target)
        result = executor.run("uname -a", timeout=5)
        self.assertEqual(result.return_code, 0)
        self.assertEqual(result.stdout, "ok")

    @patch("src.executors.local.LocalExecutor.run")
    def test_ssh_executor_run_masks_password_in_result(self, mock_run) -> None:
        raw_command = (
            "TARGET_PASSWORD='root pass' JUMP_PASSWORD=jumppass expect ssh_expect.exp"
        )
        mock_run.return_value = CommandResult(
            command=raw_command,
            return_code=0,
            stdout="TARGET_PASSWORD=rootpass ok",
            stderr="JUMP_PASSWORD=jumppass",
            duration_ms=1,
        )
        target = TargetConfig(
            mode=ExecutionMode.SSH,
            host="10.0.0.2",
            user="root",
            password="root pass",
            jump_host=SSHHopConfig(host="10.0.0.1", user="jump", password="jumppass"),
        )
        result = SSHExecutor(target).run("uname -a", timeout=5)
        self.assertIn("TARGET_PASSWORD=***", result.command)
        self.assertIn("JUMP_PASSWORD=***", result.command)
        self.assertNotIn("root pass", result.command)
        self.assertNotIn("jumppass", result.command)
        self.assertNotIn("rootpass", result.stdout)
        self.assertNotIn("jumppass", result.stderr)


if __name__ == "__main__":
    unittest.main()
