from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.core.exceptions import (
    ConfigurationError,
    DevOpsAgentError,
    ExecutionError,
    FixPlanError,
)
from src.core.models import (
    ExecutionContext,
    FixExecutionResult,
    FixPlanItem,
    K8sClusterConfig,
    RiskLevel,
    TargetConfig,
)
from src.core.node_targets import build_node_target
from src.core.utils import mask_sensitive_text
from src.remediations.tool_install import tool_install_skip_reason

if TYPE_CHECKING:
    from src.core.service import AgentService


def run_batch_fix(
    service: "AgentService",
    config: K8sClusterConfig,
    cluster_payload: dict[str, Any],
    fix_plan: list[FixPlanItem],
    *,
    confirm: bool,
    unattended: bool = False,
    canary: bool = False,
    batch_size: int = 0,
    max_failure: int = 1,
    install_confirmed_tools: bool = False,
) -> dict[str, Any]:
    """按节点分组执行聚合修复计划：风险过滤、灰度、分批、失败即停并保留未完成清单。"""
    if not confirm:
        raise FixPlanError("apply-fix-cluster 需要显式确认 --confirm")
    if batch_size < 0:
        raise ConfigurationError("batch_size 不能小于 0")
    if max_failure < 1:
        raise ConfigurationError("max_failure 不能小于 1")
    # 先校验整份计划（含会被风险过滤跳过的条目），避免计划被篡改后出现部分执行。
    service.validate_fix_plan(fix_plan)

    grouped: dict[str, list[FixPlanItem]] = {}
    for item in fix_plan:
        grouped.setdefault(item.target, []).append(item)

    skipped_items: list[dict[str, Any]] = []
    node_items: dict[str, list[FixPlanItem]] = {}
    for target, items in grouped.items():
        executable: list[FixPlanItem] = []
        for item in items:
            if unattended and item.risk_level != RiskLevel.LOW:
                skipped_items.append(
                    {
                        "target": target,
                        "fix_id": item.fix_id,
                        "risk_level": item.risk_level.value,
                        "reason": "risk_level_not_allowed",
                    }
                )
            else:
                executable.append(item)
        node_items[target] = executable

    tool_install_summary: dict[str, Any] = {
        "enabled": install_confirmed_tools,
        "installed": [],
        "skipped": [],
        "failed": [],
    }
    system_info_by_target = _system_info_by_target(cluster_payload)

    entries: dict[str, dict[str, Any]] = {}
    for target in grouped:
        status = "pending" if node_items[target] else "skipped"
        entries[target] = {"target": target, "status": status, "items": [], "error": None}

    pending_items: list[dict[str, Any]] = []
    work_targets = [target for target in grouped if node_items[target]]
    failed_nodes = 0

    def run_target(target: str) -> bool:
        nonlocal failed_nodes
        items = node_items[target]
        entry = entries[target]
        target_config: TargetConfig | None = None
        assembled: list[dict[str, Any]] = []
        try:
            target_config = build_node_target(
                config, target, target, service.connection_store
            )
            context = ExecutionContext(
                target=target_config,
                workspace=service.workspace,
                tool_whitelist=dict(config.tool_whitelist),
            )
            if install_confirmed_tools:
                _install_node_tools(
                    service,
                    context,
                    config,
                    target,
                    system_info_by_target.get(target),
                    tool_install_summary,
                )
            executed = service.apply_fix_node(context, items)
            assembled = [
                _item_result(execution, item)
                for execution, item in zip(executed, items)
            ]
        except DevOpsAgentError as exc:
            entry["status"] = "failed"
            entry["error"] = {
                "code": _node_error_code(exc),
                "message": _mask_error(exc, target_config),
            }
            failed_nodes += 1
            pending_items.extend(
                {"target": target, "fix_id": item.fix_id} for item in items
            )
            return False
        except OSError as exc:
            entry["status"] = "failed"
            entry["error"] = {
                "code": "node_transport_error",
                "message": _mask_error(exc, target_config),
            }
            failed_nodes += 1
            pending_items.extend(
                {"target": target, "fix_id": item.fix_id} for item in items
            )
            return False

        entry["items"] = assembled
        execution_ok = len(assembled) == len(items) and all(
            item["success"] for item in assembled
        )
        if execution_ok:
            entry["status"] = "success"
            return True

        failed_item = next(
            (item for item in assembled if not item["success"]), assembled[-1]
        )
        entry["status"] = "failed"
        entry["error"] = {
            "code": "fix_failed",
            "message": mask_sensitive_text(f"修复失败: {failed_item['fix_id']}"),
        }
        failed_nodes += 1
        pending_items.extend(
            {"target": target, "fix_id": item.fix_id}
            for item in items[len(assembled):]
        )
        return False

    remaining = list(work_targets)
    if canary and remaining:
        canary_target = remaining.pop(0)
        # canary 节点失败后立即停止，剩余节点不自动继续，留待人工复核后重跑。
        if not run_target(canary_target):
            for target in remaining:
                pending_items.extend(
                    {"target": target, "fix_id": item.fix_id}
                    for item in node_items[target]
                )
            remaining = []

    if remaining:
        if batch_size > 0:
            chunks = [
                remaining[index:index + batch_size]
                for index in range(0, len(remaining), batch_size)
            ]
        else:
            chunks = [remaining]
        for chunk in chunks:
            for target in chunk:
                if failed_nodes >= max_failure:
                    pending_items.extend(
                        {"target": target, "fix_id": item.fix_id}
                        for item in node_items[target]
                    )
                    continue
                run_target(target)

    nodes_output = [entries[target] for target in grouped]
    statuses = [entry["status"] for entry in nodes_output]
    summary = {
        "total_nodes": len(grouped),
        "executed_nodes": statuses.count("success") + statuses.count("failed"),
        "success_nodes": statuses.count("success"),
        "failed_nodes": statuses.count("failed"),
        "skipped_nodes": statuses.count("skipped"),
        "pending_nodes": statuses.count("pending"),
        "total_items": len(fix_plan),
        "executed_items": sum(len(entry["items"]) for entry in nodes_output),
        "failed_items": sum(
            1
            for entry in nodes_output
            for item in entry["items"]
            if not item["success"]
        ),
        "skipped_items": len(skipped_items),
        "pending_items": len(pending_items),
    }
    result = {
        "cluster": config.cluster_name,
        "scope": "k8s-cluster",
        "run_mode": "unattended" if unattended else "batch",
        "parameters": {
            "canary": canary,
            "batch_size": batch_size,
            "max_failure": max_failure,
            "install_confirmed_tools": install_confirmed_tools,
        },
        "summary": summary,
        "tool_install": tool_install_summary,
        "nodes": nodes_output,
        "skipped_items": skipped_items,
        "pending_items": pending_items,
    }
    service.log_store.write(
        "apply-fix-batch",
        {
            "action": "apply-fix-cluster",
            "cluster": config.cluster_name,
            "run_mode": result["run_mode"],
            "parameters": result["parameters"],
            "summary": summary,
            "tool_install": tool_install_summary,
            "nodes": [
                {
                    "target": entry["target"],
                    "status": entry["status"],
                    "error": entry["error"],
                }
                for entry in nodes_output
            ],
            "skipped_items": skipped_items,
            "pending_items": pending_items,
        },
    )
    return result


def _system_info_by_target(
    cluster_payload: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """从集群巡检结果中提取节点 IP 到 system_info 的映射，供工具安装使用。"""
    mapping: dict[str, dict[str, Any]] = {}
    if not isinstance(cluster_payload, dict):
        return mapping
    for node in cluster_payload.get("nodes", []):
        if not isinstance(node, dict):
            continue
        check = node.get("check")
        if not isinstance(check, dict):
            continue
        info = check.get("system_info")
        key = node.get("internal_ip") or check.get("target")
        if key and isinstance(info, dict):
            mapping[str(key)] = info
    return mapping


def _install_node_tools(
    service: "AgentService",
    context: ExecutionContext,
    config: K8sClusterConfig,
    target: str,
    system_info: dict[str, Any] | None,
    summary: dict[str, Any],
) -> None:
    """安装节点上已确认缺失的工具包；安装失败记录后继续，不中断修复流程。"""
    if not isinstance(system_info, dict):
        summary["skipped"].append({"target": target, "reason": "node_facts_unavailable"})
        return
    tools_facts = system_info.get("tools")
    if not isinstance(tools_facts, dict) or not tools_facts:
        summary["skipped"].append({"target": target, "reason": "tool_facts_unavailable"})
        return
    os_profile = system_info.get("os_profile")
    package_manager = (
        os_profile.get("package_manager") if isinstance(os_profile, dict) else None
    )
    for tool in sorted(tools_facts):
        if tools_facts[tool] is not False:
            continue
        confirmed = bool(config.tool_whitelist.get(tool))
        reason = tool_install_skip_reason(tool, confirmed, package_manager)
        if reason:
            summary["skipped"].append(
                {"target": target, "tool": tool, "reason": reason}
            )
            continue
        try:
            execution = service.install_tool(context, tool, package_manager)
        except (DevOpsAgentError, OSError) as exc:
            summary["failed"].append(
                {
                    "target": target,
                    "tool": tool,
                    "reason": "install_error",
                    "message": _mask_error(exc, context.target),
                }
            )
            continue
        if execution is None:
            summary["skipped"].append(
                {
                    "target": target,
                    "tool": tool,
                    "reason": "unsupported_package_manager",
                }
            )
        elif execution.success:
            summary["installed"].append(
                {
                    "target": target,
                    "tool": tool,
                    "package_manager": package_manager,
                    "fix_id": execution.fix_id,
                }
            )
        else:
            summary["failed"].append(
                {
                    "target": target,
                    "tool": tool,
                    "reason": "install_failed",
                    "message": execution.message,
                    "command_result": execution.command_result,
                }
            )


def _item_result(
    execution: FixExecutionResult, item: FixPlanItem
) -> dict[str, Any]:
    payload = execution.to_dict()
    payload["risk_level"] = item.risk_level.value
    payload["backup_files"] = list(item.backup_files)
    payload["rollback_command"] = item.rollback_command
    return payload


def _node_error_code(exc: DevOpsAgentError) -> str:
    if isinstance(exc, ConfigurationError):
        return "node_config_error"
    if isinstance(exc, FixPlanError):
        return "fix_failed"
    if isinstance(exc, ExecutionError):
        return "node_execution_failed"
    return "batch_node_failed"


def _mask_error(exc: Exception, target: TargetConfig | None) -> str:
    masked = mask_sensitive_text(str(exc))
    if target is None:
        return masked
    passwords = [
        password
        for password in (
            target.password,
            target.jump_host and target.jump_host.password,
        )
        if isinstance(password, str) and password
    ]
    for password in passwords:
        masked = masked.replace(password, "***")
    return masked
