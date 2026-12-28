from __future__ import annotations

from pathlib import Path

from src.core.exceptions import ConfigurationError
from src.core.models import (
    ExecutionMode,
    K8sClusterConfig,
    SSHHopConfig,
    TargetConfig,
    TargetRole,
)
from src.core.utils import load_json_file


class ConnectionStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def load_target(self, file_name: str) -> TargetConfig:
        return self._parse_target(self._load_payload(file_name))

    def load_cluster_config(self, file_name: str) -> K8sClusterConfig:
        payload = self._load_payload(file_name)
        if not payload.get("cluster_name"):
            raise ConfigurationError("集群配置缺少 cluster_name 字段")
        master_payload = payload.get("master")
        master = self._parse_target(master_payload) if master_payload else None
        return K8sClusterConfig(
            cluster_name=payload["cluster_name"],
            entry_mode=payload.get("entry_mode", "auto"),
            api_server=payload.get("api_server"),
            kubeconfig=payload.get("kubeconfig"),
            api_token_ref=payload.get("api_token_ref"),
            master=master,
            node_scope=payload.get("node_scope", "none"),
            explicit_nodes=payload.get("explicit_nodes", []),
            node_ssh_template=payload.get("node_ssh_template", {}),
            node_credential_exceptions=payload.get("node_credential_exceptions", {}),
            tool_whitelist=payload.get("tool_whitelist", {}),
            thresholds=payload.get("thresholds", {}),
            max_nodes=payload.get("max_nodes", 50),
            api_timeout=payload.get("api_timeout", 15),
            node_timeout=payload.get("node_timeout", 30),
        )

    def _load_payload(self, file_name: str) -> dict:
        path = Path(file_name)
        if not path.is_absolute():
            path = self.root / file_name
        if not path.exists():
            raise ConfigurationError(f"配置不存在: {path}")
        payload = load_json_file(path)
        if not isinstance(payload, dict):
            raise ConfigurationError(f"配置格式错误: {path}")
        return payload

    def _parse_target(self, payload: dict) -> TargetConfig:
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
