from __future__ import annotations

import subprocess
import time

from src.core.exceptions import ExecutionError
from src.core.models import CommandResult
from src.executors.base import BaseExecutor


class LocalExecutor(BaseExecutor):
    def run(self, command: str, timeout: int = 30) -> CommandResult:
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                command,
                shell=True,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExecutionError(f"本地命令执行超时: {command}") from exc

        duration_ms = int((time.perf_counter() - started) * 1000)
        result = CommandResult(
            command=command,
            return_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            duration_ms=duration_ms,
        )
        return result
