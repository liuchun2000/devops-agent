from __future__ import annotations

from pathlib import Path
from typing import Any

from src.checks.k8s_cluster.cluster_checks import (
    build_cluster_checks,
    run_cluster_checks,
)
from src.checks.runner import build_checks_for_role, run_checks
from src.core.exceptions import ConfigurationError, FixPlanError
from src.core.models import (
    CheckResult,
    CheckStatus,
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
from src.detectors.k8s_cluster import K8sClusterDetector
from src.detectors.system import SystemDetector, classify_environment
from src.executors.factory import build_executor
from src.remediations.command_policy import CommandPolicy
from src.remediations.fixes import build_fix_plan_item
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
        self.command_policy = command_policy or CommandPolicy()

    def check(self, context: ExecutionContext) -> dict[str, Any]:
        executor = build_executor(context)
        system_info = self.system_detector.detect(context, executor)
        environment_type = classify_environment(system_info)
        checks = build_checks_for_role(context.target.role)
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
        """通道 A 集群级只读巡检；节点枚举与逐节点执行属于阶段 2。"""
        if config.node_scope != "none":
            raise ConfigurationError("当前仅支持 node_scope=none 的集群级只读检查")
        cluster_info = self.cluster_detector.detect(config)
        context = ExecutionContext(
            target=config.master
            or TargetConfig(mode=ExecutionMode.LOCAL, role=TargetRole.K8S_NODE),
            workspace=self.workspace,
        )
        results = run_cluster_checks(build_cluster_checks(), context, cluster_info)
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
            "nodes": [],
            "node_collection_errors": {},
            "summary": {
                "total_nodes": len(cluster_info.nodes),
                "checked_nodes": 0,
                "unreachable_nodes": 0,
                "issue_nodes": 0,
            },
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
            },
        )
        return payload

    def build_fix_plan(self, check_results: list[CheckResult]) -> list[FixPlanItem]:
        plan_items: list[FixPlanItem] = []
        for result in check_results:
            plan_item = build_fix_plan_item(result)
            if plan_item:
                plan_items.append(plan_item)
        return plan_items

    def apply_fix(
        self, context: ExecutionContext, fix_plan_items: list[FixPlanItem], confirm: bool
    ) -> list[FixExecutionResult]:
        if not confirm:
            raise FixPlanError("apply-fix 需要显式确认 --confirm")
        # 执行前先校验整份计划，避免黑名单项在部分修复已落地后才被发现。
        for item in fix_plan_items:
            decision = self.command_policy.check(item.command)
            if not decision.allowed:
                raise FixPlanError(
                    f"修复命令被策略禁止: {item.fix_id}（{decision.rule_id}: {decision.reason}）"
                )
        executor = build_executor(context)
        executed: list[FixExecutionResult] = []
        for item in fix_plan_items:
            command = item.command
            if context.target.mode.value == "ssh" and command.strip().startswith("sudo "):
                command = _wrap_sudo_command(command)
            result = executor.run(command, timeout=30)
            success = result.return_code == 0
            message = "修复执行成功" if success else "修复执行失败"
            executed.append(
                FixExecutionResult(
                    fix_id=item.fix_id,
                    success=success,
                    command_result=result.to_dict(),
                    message=message,
                )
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
            else:
                raise FixPlanError(f"修复失败: {item.fix_id}")
        return executed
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
