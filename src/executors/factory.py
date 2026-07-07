from __future__ import annotations

from src.core.models import ExecutionContext, ExecutionMode
from src.executors.base import BaseExecutor
from src.executors.local import LocalExecutor
from src.executors.ssh import SSHExecutor


def build_executor(context: ExecutionContext) -> BaseExecutor:
    if context.target.mode == ExecutionMode.LOCAL:
        return LocalExecutor()
    if context.target.mode == ExecutionMode.SSH:
        return SSHExecutor(context.target)
    raise ValueError(f"未知执行模式: {context.target.mode}")
