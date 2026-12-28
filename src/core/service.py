from __future__ import annotations

from pathlib import Path
from typing import Any

from src.checks.k8s_cluster.cluster_checks import (
    build_cluster_checks,
    run_cluster_checks,
)
from src.checks.runner import build_checks_for_role, run_checks
from src.checks.thresholds import resolve_thresholds
from src.core.exceptions import (
    ConfigurationError,
    DevOpsAgentError,
    ExecutionError,
    FixPlanError,
    UnsupportedOSError,
)
from src.core.models import (
    CheckResult,
    CheckStatus,
    ClusterInfo,
    ExecutionContext,
    ExecutionMode,
    FixExecutionResult,
    FixPlanItem,
    K8sClusterConfig,
    Severity,
    SuggestedFix,
    SuggestedFixStatus,
    TargetConfig,
    TargetRole,
)
from src.core.node_targets import build_node_target, select_nodes
from src.core.utils import mask_sensitive_text
from src.detectors.k8s_cluster import K8sClusterDetector
from src.detectors.system import SystemDetector, classify_environment
from src.executors.factory import build_executor
from src.remediations.command_policy import CommandPolicy
from src.remediations.fixes import build_fix_plan_item
from src.remediations.tool_install import build_tool_install_command
from src.storage.connection_store import ConnectionStore
from src.storage.experience_store import ExperienceStore
from src.storage.log_store import OperationLogStore


class AgentService:
    def __init__(
        self, workspace: Path, command_policy: CommandPolicy | None = None
    ) -> None:
        self.workspace = workspace
        self.log_store = OperationLogStore(workspace / "oplog")
        self.experience_store = ExperienceStore(workspace / "experience")
        self.system_detector = SystemDetector(workspace / "src/shell/collect_system_info.sh")
        self.cluster_detector = K8sClusterDetector()
        self.connection_store = ConnectionStore(workspace / "third-depend")
        self.command_policy = command_policy or CommandPolicy()

    def check(self, context: ExecutionContext) -> dict[str, Any]:
        executor = build_executor(context)
        system_info = self.system_detector.detect(context, executor)
        environment_type = classify_environment(system_info)
        checks = build_checks_for_role(
            context.target.role, environment_type=environment_type
        )
        results = run_checks(checks, context, system_info)
        payload = {
            "target": context.target.host,
            "target_role": context.target.role.value,
            "environment_type": environment_type,
            "system_info": system_info.to_dict(),
            "results": [result.to_dict() for result in results],
        }
        self.log_store.write(
            "check",
            {
                "action": "check",
                "target": context.target.host,
                "target_role": context.target.role.value,
                "environment_type": environment_type,
                "results": payload["results"],
            },
        )
        return payload

    def check_cluster(self, config: K8sClusterConfig) -> dict[str, Any]:
        """通道 A 控制面只读巡检，按 node_scope 枚举并汇总通道 B 节点检查。"""
        thresholds = resolve_thresholds(config.thresholds)
        cluster_info = self.cluster_detector.detect(config)
        context = ExecutionContext(
            target=config.master
            or TargetConfig(mode=ExecutionMode.LOCAL, role=TargetRole.K8S_NODE),
            workspace=self.workspace,
            thresholds=thresholds,
            tool_whitelist=dict(config.tool_whitelist),
        )
        results = run_cluster_checks(build_cluster_checks(), context, cluster_info)
        node_entries, node_collection_errors, node_summary = self._run_node_checks(
            config, cluster_info, thresholds
        )
        payload = {
            "cluster": config.cluster_name,
            "scope": "k8s-cluster",
            "entry_mode": cluster_info.entry_mode,
            "node_scope": config.node_scope,
            "target_role": TargetRole.K8S_NODE.value,
            "environment_type": cluster_info.environment_type,
            "control_plane": {
                "api_status": cluster_info.api_status,
                "nodes": cluster_info.nodes,
                "control_plane": cluster_info.control_plane,
                "etcd": cluster_info.etcd,
                "workloads": cluster_info.workloads,
                "events": cluster_info.events,
                "certificates": cluster_info.certificates,
                "networking": cluster_info.networking,
            },
            "collection_errors": cluster_info.collection_errors,
            "results": [result.to_dict() for result in results],
            "nodes": node_entries,
            "node_collection_errors": node_collection_errors,
            "summary": node_summary,
        }
        self.log_store.write(
            "check-k8s",
            {
                "action": "check-k8s",
                "cluster": config.cluster_name,
                "entry_mode": cluster_info.entry_mode,
                "node_scope": config.node_scope,
                "environment_type": cluster_info.environment_type,
                "collection_errors": cluster_info.collection_errors,
                "results": payload["results"],
                "node_collection_errors": node_collection_errors,
                "summary": payload["summary"],
                "nodes": [
                    {
                        "name": entry["name"],
                        "internal_ip": entry["internal_ip"],
                        "error": entry["error"],
                    }
                    for entry in node_entries
                ],
            },
        )
        return payload

    def _run_node_checks(
        self,
        config: K8sClusterConfig,
        cluster_info: ClusterInfo,
        thresholds: dict[str, dict[str, float]],
    ) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, int]]:
        """逐节点复用单机巡检，单节点失败记录错误并继续处理其它节点。"""
        selected = select_nodes(config, cluster_info)
        pod_cidr = cluster_info.networking.get("pod_cidr")
        cluster_facts = {"pod_cidr": pod_cidr} if pod_cidr else {}
        entries: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        checked_nodes = 0
        unreachable_nodes = 0
        issue_nodes = 0

        for node in selected:
            name = node["name"] or node["internal_ip"] or "unknown"
            entry: dict[str, Any] = {
                "name": name,
                "internal_ip": node["internal_ip"],
                "api_ready": node["api_ready"],
                "check": None,
                "error": None,
            }
            target: TargetConfig | None = None
            try:
                target = build_node_target(
                    config, name, node["internal_ip"], self.connection_store
                )
                node_payload = self.check(
                    ExecutionContext(
                        target=target,
                        workspace=self.workspace,
                        thresholds=thresholds,
                        tool_whitelist=dict(config.tool_whitelist),
                        cluster_facts=dict(cluster_facts),
                    )
                )
            except DevOpsAgentError as exc:
                code = _node_error_code(exc)
                message = _mask_node_error(str(exc), target)
            except OSError as exc:
                code = "node_transport_error"
                message = _mask_node_error(str(exc), target)
            else:
                entry["check"] = node_payload
                checked_nodes += 1
                if any(
                    item["status"] in {"warn", "fail", "error"}
                    for item in node_payload["results"]
                ):
                    issue_nodes += 1
                entries.append(entry)
                continue

            entry["error"] = {"code": code, "message": message}
            errors[name] = f"{code}: {message}"
            unreachable_nodes += 1
            entries.append(entry)

        return entries, errors, {
            "total_nodes": (
                len(selected) if config.node_scope != "none" else len(cluster_info.nodes)
            ),
            "checked_nodes": checked_nodes,
            "unreachable_nodes": unreachable_nodes,
            "issue_nodes": issue_nodes,
        }

    def build_fix_plan(self, check_results: list[CheckResult]) -> list[FixPlanItem]:
        plan_items: list[FixPlanItem] = []
        for result in check_results:
            plan_item = build_fix_plan_item(result)
            if plan_item:
                plan_items.append(plan_item)
        return plan_items

    def validate_fix_plan(self, fix_plan_items: list[FixPlanItem]) -> None:
        """执行前校验整份计划，避免禁止项在部分修复已落地后才被发现。"""
        for item in fix_plan_items:
            decision = self.command_policy.check(item.command)
            if not decision.allowed:
                raise FixPlanError(
                    f"修复命令被策略禁止: {item.fix_id}（{decision.rule_id}: {decision.reason}）"
                )

    def apply_fix(
        self, context: ExecutionContext, fix_plan_items: list[FixPlanItem], confirm: bool
    ) -> list[FixExecutionResult]:
        if not confirm:
            raise FixPlanError("apply-fix 需要显式确认 --confirm")
        self.validate_fix_plan(fix_plan_items)
        executor = build_executor(context)
        executed: list[FixExecutionResult] = []
        for item in fix_plan_items:
            result = self._execute_fix_item(context, executor, item)
            executed.append(result)
            if not result.success:
                raise FixPlanError(f"修复失败: {item.fix_id}")
        return executed

    def apply_fix_node(
        self, context: ExecutionContext, fix_plan_items: list[FixPlanItem]
    ) -> list[FixExecutionResult]:
        """批量模式执行单节点修复项：逐项返回结果，失败项返回后立即停止且不抛异常。"""
        if not fix_plan_items:
            return []
        self.validate_fix_plan(fix_plan_items)
        executor = build_executor(context)
        executed: list[FixExecutionResult] = []
        for item in fix_plan_items:
            result = self._execute_fix_item(context, executor, item)
            executed.append(result)
            if not result.success:
                break
        return executed

    def install_tool(
        self,
        context: ExecutionContext,
        tool: str,
        package_manager: str | None,
        executor: Any | None = None,
    ) -> FixExecutionResult | None:
        """执行已确认工具包的受控安装；工具或包管理器不在白名单内时返回 None。"""
        command = build_tool_install_command(tool, package_manager)
        if not command:
            return None
        decision = self.command_policy.check(command)
        if not decision.allowed:
            raise FixPlanError(
                f"安装命令被策略禁止: {tool}（{decision.rule_id}: {decision.reason}）"
            )
        if executor is None:
            executor = build_executor(context)
        run_command = command
        if context.target.mode.value == "ssh" and run_command.strip().startswith("sudo "):
            run_command = _wrap_sudo_command(run_command)
        # 软件包安装可能耗时较长，单独放宽超时时间。
        result = executor.run(run_command, timeout=300)
        success = result.return_code == 0
        execution = FixExecutionResult(
            fix_id=f"install-{tool}",
            success=success,
            command_result=result.to_dict(),
            message="工具安装成功" if success else "工具安装失败",
        )
        self.log_store.write(
            f"install-tool-{tool}",
            {
                "action": "install-tool",
                "target": context.target.host,
                "tool": tool,
                "package_manager": package_manager,
                "success": success,
                "command_result": result.to_dict(),
            },
        )
        return execution

    def _execute_fix_item(
        self,
        context: ExecutionContext,
        executor: Any,
        item: FixPlanItem,
    ) -> FixExecutionResult:
        command = item.command
        if context.target.mode.value == "ssh" and command.strip().startswith("sudo "):
            command = _wrap_sudo_command(command)
        result = executor.run(command, timeout=30)
        success = result.return_code == 0
        message = "修复执行成功" if success else "修复执行失败"
        execution = FixExecutionResult(
            fix_id=item.fix_id,
            success=success,
            command_result=result.to_dict(),
            message=message,
        )
        self.log_store.write(
            "fix",
            {
                "action": "apply-fix",
                "target": context.target.host,
                "fix_id": item.fix_id,
                "risk_level": item.risk_level.value,
                "backup_files": item.backup_files,
                "rollback_command": item.rollback_command,
                "success": success,
                "command_result": result.to_dict(),
            },
        )
        if success:
            self.experience_store.append(
                context.target.role.value,
                item.fix_id,
                item.effect,
                item.command,
                item.check_id,
            )
        return execution
def parse_cluster_check_results(payload: dict[str, Any]) -> list[CheckResult]:
    """聚合集群级结果与各节点单机结果，保留节点 IP 作为 target。"""
    results = parse_check_results(payload)
    for node in payload.get("nodes", []):
        if not isinstance(node, dict):
            continue
        check_payload = node.get("check")
        if isinstance(check_payload, dict):
            results.extend(parse_check_results(check_payload))
    return results


def parse_check_results(payload: dict[str, Any]) -> list[CheckResult]:
    results: list[CheckResult] = []
    for item in payload.get("results", []):
        suggested_fix_details = None
        raw_fix_details = item.get("suggested_fix_details")
        if raw_fix_details:
            suggested_fix_details = SuggestedFix(**raw_fix_details)
        results.append(
            CheckResult(
                target=item["target"],
                environment_type=item["environment_type"],
                check_id=item["check_id"],
                status=CheckStatus(item["status"]),
                severity=Severity(item["severity"]),
                summary=item["summary"],
                details=item["details"],
                suggested_fix=SuggestedFixStatus(item.get("suggested_fix", "unknown")),
                suggested_fix_details=suggested_fix_details,
                can_auto_fix=item.get("can_auto_fix", False),
            )
        )
    return results


def _wrap_sudo_command(command: str) -> str:
    return command.replace("sudo ", "sudo -S -p '' ", 1)


def _node_error_code(exc: DevOpsAgentError | OSError) -> str:
    if isinstance(exc, UnsupportedOSError):
        return "unsupported_os"
    if isinstance(exc, ConfigurationError):
        return "node_config_error"
    if isinstance(exc, ExecutionError):
        return "node_collection_failed"
    if isinstance(exc, OSError):
        return "node_transport_error"
    return "node_check_failed"


def _mask_node_error(message: str, target: TargetConfig | None) -> str:
    masked = mask_sensitive_text(message)
    if target is None:
        return masked
    passwords = [
        password
        for password in (target.password, target.jump_host and target.jump_host.password)
        if isinstance(password, str) and password
    ]
    for password in passwords:
        masked = masked.replace(password, "***")
    return masked
