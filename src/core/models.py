from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


class ExecutionMode(str, Enum):
    LOCAL = "local"
    SSH = "ssh"


class TargetRole(str, Enum):
    PHYSICAL = "physical"
    VM = "vm"
    K8S_NODE = "k8s-node"


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class CheckStatus(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    ERROR = "error"


class SuggestedFixStatus(str, Enum):
    FALSE = "false"
    TRUE = "true"
    UNKNOWN = "unknown"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(slots=True)
class SSHHopConfig:
    host: str
    user: str
    port: int = 22
    password: str | None = None


@dataclass(slots=True)
class TargetConfig:
    mode: ExecutionMode
    host: str = "localhost"
    user: str | None = None
    port: int = 22
    password: str | None = None
    role: TargetRole = TargetRole.PHYSICAL
    jump_host: SSHHopConfig | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ExecutionContext:
    target: TargetConfig
    workspace: Path
    started_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    # 规则层可配置阈值（已合并默认值）与工具包确认状态；单机与集群巡检统一从这里读取。
    thresholds: dict[str, dict[str, float]] = field(default_factory=dict)
    tool_whitelist: dict[str, bool] = field(default_factory=dict)
    # 节点级规则需要但目前只存在于控制面的事实（如集群 pod_cidr），单机执行时为空。
    cluster_facts: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class CommandResult:
    command: str
    return_code: int
    stdout: str
    stderr: str
    duration_ms: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SystemInfo:
    hostname: str
    os_type: str
    os_version: str
    kernel_version: str
    virtualization_type: str
    target_role: str
    cpu_usage_percent: float
    memory_usage_percent: float
    disk_usage_percent: float
    network_default_interface: str
    network_rx_bytes: int
    network_tx_bytes: int
    sysctl: dict[str, str]
    config_values: dict[str, Any] = field(default_factory=dict)
    vm_insights: dict[str, Any] = field(default_factory=dict)
    os_profile: dict[str, Any] = field(default_factory=dict)
    partitions: list[dict[str, Any]] = field(default_factory=list)
    # 阶段 3 追加的节点插件与主机扩展事实，均按“缺字段默认空”向后兼容。
    node_plugins: dict[str, Any] = field(default_factory=dict)
    gpu: dict[str, Any] = field(default_factory=dict)
    network_link: dict[str, Any] = field(default_factory=dict)
    network_bandwidth: dict[str, Any] = field(default_factory=dict)
    hardware: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, bool] = field(default_factory=dict)
    collection_errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SuggestedFix:
    fix_id: str
    description: str
    command_preview: str
    effect: str
    impact: str
    can_auto_fix: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CheckResult:
    target: str
    environment_type: str
    check_id: str
    status: CheckStatus
    severity: Severity
    summary: str
    details: dict[str, Any]
    suggested_fix: SuggestedFixStatus = SuggestedFixStatus.UNKNOWN
    suggested_fix_details: SuggestedFix | None = None
    can_auto_fix: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["status"] = self.status.value
        payload["severity"] = self.severity.value
        payload["suggested_fix"] = self.suggested_fix.value
        return payload


@dataclass(slots=True)
class FixPlanItem:
    fix_id: str
    check_id: str
    target: str
    command: str
    effect: str
    impact: str
    failure_handling: str
    risk_level: RiskLevel = RiskLevel.MEDIUM
    backup_files: list[str] = field(default_factory=list)
    rollback_command: str = ""

    def __post_init__(self) -> None:
        self.risk_level = RiskLevel(self.risk_level)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["risk_level"] = self.risk_level.value
        return payload


@dataclass(slots=True)
class FixExecutionResult:
    fix_id: str
    success: bool
    command_result: dict[str, Any]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class K8sClusterConfig:
    cluster_name: str
    entry_mode: str = "auto"
    api_server: str | None = None
    kubeconfig: str | None = None
    api_token_ref: str | None = None
    master: TargetConfig | None = None
    node_scope: str = "none"
    explicit_nodes: list[str] = field(default_factory=list)
    node_ssh_template: dict[str, Any] = field(default_factory=dict)
    node_credential_exceptions: dict[str, str] = field(default_factory=dict)
    tool_whitelist: dict[str, bool] = field(default_factory=dict)
    thresholds: dict[str, Any] = field(default_factory=dict)
    max_nodes: int = 50
    api_timeout: int = 15
    node_timeout: int = 30


@dataclass(slots=True)
class ClusterInfo:
    cluster_name: str
    entry_mode: str
    environment_type: str = "unknown"
    api_status: dict[str, Any] = field(default_factory=dict)
    nodes: list[dict[str, Any]] = field(default_factory=list)
    control_plane: dict[str, Any] = field(default_factory=dict)
    etcd: dict[str, Any] = field(default_factory=dict)
    workloads: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    certificates: dict[str, Any] = field(default_factory=dict)
    networking: dict[str, Any] = field(default_factory=dict)
    collection_errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
