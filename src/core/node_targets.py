from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from src.core.exceptions import ConfigurationError
from src.core.models import (
    ClusterInfo,
    ExecutionMode,
    K8sClusterConfig,
    SSHHopConfig,
    TargetConfig,
    TargetRole,
)
from src.storage.connection_store import ConnectionStore


def select_nodes(
    config: K8sClusterConfig, cluster_info: ClusterInfo
) -> list[dict[str, Any]]:
    """按 node_scope 从集群事实中枚举待检查节点，不负责连接与判定。"""
    if config.node_scope == "none":
        return []
    if config.node_scope not in {"all", "explicit"}:
        raise ConfigurationError(f"不支持的 node_scope: {config.node_scope}")

    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    if config.node_scope == "all":
        if not cluster_info.nodes and cluster_info.collection_errors.get("nodes"):
            raise ConfigurationError(
                "node_scope=all 但节点列表采集失败，请改用 node_scope=explicit 指定节点"
            )
        for node in cluster_info.nodes:
            if not isinstance(node, dict):
                continue
            entry = _node_entry(node.get("name"), node.get("internal_ip"), node.get("ready"))
            key = _dedup_key(entry)
            if key not in seen:
                seen.add(key)
                nodes.append(entry)
    else:
        explicit = [
            item.strip()
            for item in config.explicit_nodes
            if isinstance(item, str) and item.strip()
        ]
        if not explicit:
            raise ConfigurationError("node_scope=explicit 需要配置 explicit_nodes")
        for requested in explicit:
            matched = next(
                (
                    node
                    for node in cluster_info.nodes
                    if isinstance(node, dict)
                    and (node.get("name") == requested or node.get("internal_ip") == requested)
                ),
                None,
            )
            if matched:
                entry = _node_entry(
                    matched.get("name") or requested,
                    matched.get("internal_ip"),
                    matched.get("ready"),
                )
            else:
                # API 不可达或节点未出现在列表中时，显式值按节点地址独立尝试，避免被静默跳过。
                entry = _node_entry(requested, requested, None)
            key = _dedup_key(entry)
            if key not in seen:
                seen.add(key)
                nodes.append(entry)

    if len(nodes) > config.max_nodes:
        raise ConfigurationError(
            f"待检查节点数 {len(nodes)} 超过 max_nodes={config.max_nodes}，请显式调整配置"
        )
    return nodes


def build_node_target(
    config: K8sClusterConfig,
    node_name: str,
    internal_ip: str | None,
    connection_store: ConnectionStore,
) -> TargetConfig:
    """构造单节点 SSH 执行目标：例外连接配置优先，否则使用统一凭证模板。"""
    if not isinstance(internal_ip, str) or not internal_ip.strip():
        raise ConfigurationError("节点缺少 internal_ip，无法建立 SSH 连接")

    exception_ref = config.node_credential_exceptions.get(
        node_name
    ) or config.node_credential_exceptions.get(internal_ip)
    if exception_ref:
        target = connection_store.load_target(exception_ref)
        target.mode = ExecutionMode.SSH
        target.host = internal_ip
        target.role = TargetRole.K8S_NODE
        return target

    return _target_from_template(config.node_ssh_template, internal_ip, connection_store)


def _target_from_template(
    template: dict[str, Any],
    internal_ip: str,
    connection_store: ConnectionStore,
) -> TargetConfig:
    password = _resolve_password(template, connection_store)
    jump_host = _resolve_jump_host(template, connection_store)
    return TargetConfig(
        mode=ExecutionMode.SSH,
        host=internal_ip,
        user=template.get("user"),
        port=int(template.get("port", 22)),
        password=password,
        role=TargetRole.K8S_NODE,
        jump_host=jump_host,
        metadata=dict(template.get("metadata") or {}),
    )


def _resolve_password(
    template: dict[str, Any], connection_store: ConnectionStore
) -> str | None:
    if "password" in template and template["password"] is not None:
        return str(template["password"])
    ref = template.get("password_ref")
    if not ref:
        return None
    reference = str(ref)
    if reference.startswith("env:"):
        return _read_env_password(reference[4:])
    return _read_password_file(Path(reference), connection_store.root)


def _read_env_password(variable: str) -> str | None:
    value = os.environ.get(variable)
    if not value:
        raise ConfigurationError(f"节点凭证引用的环境变量未设置: {variable}")
    return value.strip()


def _read_password_file(path: Path, base_dir: Path) -> str | None:
    if not path.is_absolute():
        path = base_dir / path
    if not path.exists():
        raise ConfigurationError(f"节点凭证文件不存在: {path}")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ConfigurationError(f"节点凭证文件为空: {path}")
    return value


def _resolve_jump_host(
    template: dict[str, Any], connection_store: ConnectionStore
) -> SSHHopConfig | None:
    jump = template.get("jump_host")
    if not jump:
        return None
    if isinstance(jump, str):
        referenced = connection_store.load_target(jump)
        if referenced.jump_host is not None:
            return referenced.jump_host
        if not referenced.host:
            raise ConfigurationError(f"跳板机引用配置缺少 host: {jump}")
        return SSHHopConfig(
            host=referenced.host,
            user=referenced.user or "",
            port=referenced.port,
            password=referenced.password,
        )
    if isinstance(jump, dict):
        return SSHHopConfig(
            host=jump["host"],
            user=jump["user"],
            port=int(jump.get("port", 22)),
            password=jump.get("password"),
        )
    raise ConfigurationError("jump_host 配置格式错误")


def _node_entry(
    name: Any, internal_ip: Any, api_ready: Any
) -> dict[str, Any]:
    return {
        "name": str(name) if name else None,
        "internal_ip": str(internal_ip) if internal_ip else None,
        "api_ready": bool(api_ready) if api_ready is not None else None,
    }


def _dedup_key(entry: dict[str, Any]) -> str:
    return entry["name"] or entry["internal_ip"] or "unknown"
