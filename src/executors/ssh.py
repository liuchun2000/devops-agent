from __future__ import annotations

import os
import shlex
import time
from pathlib import Path

from src.core.exceptions import ExecutionError
from src.core.models import CommandResult, TargetConfig
from src.core.utils import mask_sensitive_text
from src.executors.base import BaseExecutor
from src.executors.local import LocalExecutor


class SSHExecutor(BaseExecutor):
    def __init__(self, target: TargetConfig) -> None:
        self.target = target
        self.local_executor = LocalExecutor()

    def run(self, command: str, timeout: int = 30) -> CommandResult:
        ssh_command = self._build_ssh_command(command, timeout)
        started = time.perf_counter()
        result = self.local_executor.run(ssh_command, timeout=timeout)
        duration_ms = int((time.perf_counter() - started) * 1000)
        return CommandResult(
            command=mask_sensitive_text(ssh_command),
            return_code=result.return_code,
            stdout=mask_sensitive_text(result.stdout),
            stderr=mask_sensitive_text(result.stderr),
            duration_ms=duration_ms,
        )

    def _build_ssh_command(self, command: str, timeout: int = 30) -> str:
        if not self.target.user:
            raise ExecutionError("SSH 模式缺少 user 配置")
        if not self.target.password:
            raise ExecutionError("SSH 模式缺少 password 配置")

        expect_script = Path(__file__).resolve().parent.parent / "shell/ssh_expect.exp"
        env_parts = [
            f"TARGET_HOST={shlex.quote(self.target.host)}",
            f"TARGET_PORT={shlex.quote(str(self.target.port))}",
            f"TARGET_USER={shlex.quote(self.target.user)}",
            f"TARGET_PASSWORD={shlex.quote(self.target.password)}",
            f"REMOTE_COMMAND={shlex.quote(command)}",
            f"EXPECT_TIMEOUT={shlex.quote(str(timeout))}",
        ]
        if self.target.jump_host:
            jump = self.target.jump_host
            if not jump.password:
                raise ExecutionError("跳板机模式缺少 jump_host.password 配置")
            env_parts.extend(
                [
                    "USE_JUMP=1",
                    f"JUMP_HOST={shlex.quote(jump.host)}",
                    f"JUMP_PORT={shlex.quote(str(jump.port))}",
                    f"JUMP_USER={shlex.quote(jump.user)}",
                    f"JUMP_PASSWORD={shlex.quote(jump.password)}",
                ]
            )
        else:
            env_parts.append("USE_JUMP=0")

        return " ".join([*env_parts, "expect", shlex.quote(str(expect_script))])
