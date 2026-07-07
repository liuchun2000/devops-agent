from __future__ import annotations

from pathlib import Path

from src.core.exceptions import ConfigurationError
from src.core.models import ExecutionMode, SSHHopConfig, TargetConfig, TargetRole
from src.core.utils import load_json_file


class ConnectionStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def load_target(self, file_name: str) -> TargetConfig:
        path = self.root / file_name
        if not path.exists():
            raise ConfigurationError(f"连接配置不存在: {path}")
        payload = load_json_file(path)
        if "mode" not in payload:
            raise ConfigurationError("连接配置缺少 mode 字段")

        jump_host = None
        if payload.get("jump_host"):
            jump = payload["jump_host"]
            jump_host = SSHHopConfig(
                host=jump["host"],
                user=jump["user"],
                port=jump.get("port", 22),
                password=jump.get("password"),
            )

        return TargetConfig(
            mode=ExecutionMode(payload["mode"]),
            host=payload.get("host", "localhost"),
            user=payload.get("user"),
            port=payload.get("port", 22),
            password=payload.get("password"),
            role=TargetRole(payload.get("role", "physical")),
            jump_host=jump_host,
            metadata=payload.get("metadata", {}),
        )
