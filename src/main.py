from __future__ import annotations

import argparse
import json
from pathlib import Path

from src.checks.thresholds import resolve_thresholds
from src.core.exceptions import ConfigurationError
from src.core.models import (
    ExecutionContext,
    ExecutionMode,
    FixPlanItem,
    TargetConfig,
    TargetRole,
)
from src.core.service import (
    AgentService,
    parse_check_results,
    parse_cluster_check_results,
)
from src.core.utils import dump_json_file, load_json_file, sanitize_payload
from src.orchestration.batch_runner import run_batch_fix
from src.storage.connection_store import ConnectionStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DevOps Agent V1")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("check", help="执行巡检")
    check_parser.add_argument("--mode", choices=["local", "ssh"], required=True)
    check_parser.add_argument("--target", default="localhost")
    check_parser.add_argument("--user")
    check_parser.add_argument("--port", type=int, default=22)
    check_parser.add_argument("--password")
    check_parser.add_argument("--connection-file")
    check_parser.add_argument(
        "--target-role", choices=["physical", "vm", "k8s-node"], default="physical"
    )
    check_parser.add_argument(
        "--thresholds-file",
        help="阈值配置 JSON 文件，结构与集群配置 thresholds 一致；缺省使用默认阈值",
    )
    check_parser.add_argument("--output", required=True)

    cluster_parser = subparsers.add_parser(
        "check-k8s", help="执行 k8s 集群巡检（通道 A，按 node_scope 启用通道 B）"
    )
    cluster_parser.add_argument(
        "--config", required=True, help="third-depend/ 下的集群配置文件名或绝对路径"
    )
    cluster_parser.add_argument("--output", required=True)

    plan_fix_parser = subparsers.add_parser("plan-fix", help="生成修复计划")
    plan_fix_parser.add_argument("--input", required=True)
    plan_fix_parser.add_argument("--output", required=True)

    apply_fix_parser = subparsers.add_parser("apply-fix", help="执行修复计划")
    apply_fix_parser.add_argument("--mode", choices=["local", "ssh"], required=True)
    apply_fix_parser.add_argument("--target", default="localhost")
    apply_fix_parser.add_argument("--user")
    apply_fix_parser.add_argument("--port", type=int, default=22)
    apply_fix_parser.add_argument("--password")
    apply_fix_parser.add_argument("--connection-file")
    apply_fix_parser.add_argument(
        "--target-role", choices=["physical", "vm", "k8s-node"], default="physical"
    )
    apply_fix_parser.add_argument("--input", required=True)
    apply_fix_parser.add_argument("--output", required=True)
    apply_fix_parser.add_argument("--confirm", action="store_true")

    batch_fix_parser = subparsers.add_parser(
        "apply-fix-cluster", help="按集群配置批量执行聚合修复计划"
    )
    batch_fix_parser.add_argument(
        "--config", required=True, help="third-depend/ 下的集群配置文件名或绝对路径"
    )
    batch_fix_parser.add_argument("--input", required=True, help="plan-fix 输出 JSON")
    batch_fix_parser.add_argument("--output", required=True)
    batch_fix_parser.add_argument(
        "--check-result", help="check-k8s 输出 JSON，启用工具安装时用于读取节点缺失工具与包管理器"
    )
    batch_fix_parser.add_argument("--confirm", action="store_true")
    batch_fix_parser.add_argument(
        "--unattended", action="store_true", help="无人值守模式，仅执行 low 风险白名单项"
    )
    batch_fix_parser.add_argument(
        "--canary", action="store_true", help="先将首个节点作为灰度执行，失败即停"
    )
    batch_fix_parser.add_argument(
        "--batch-size", type=int, default=0, help="每批节点数，0 表示不拆分批次"
    )
    batch_fix_parser.add_argument(
        "--max-failure", type=int, default=1, help="允许的最大失败节点数，达到后停止"
    )
    batch_fix_parser.add_argument(
        "--install-confirmed-tools",
        action="store_true",
        help="安装 tool_whitelist 已确认缺失的工具包，需同时提供 --check-result",
    )
    return parser


def build_target_config(args: argparse.Namespace, workspace: Path) -> TargetConfig:
    if args.connection_file:
        store = ConnectionStore(workspace / "third-depend")
        return store.load_target(args.connection_file)
    return TargetConfig(
        mode=ExecutionMode(args.mode),
        host=args.target,
        user=args.user,
        port=args.port,
        password=args.password,
        role=TargetRole(args.target_role),
    )


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    workspace = Path(__file__).resolve().parent.parent
    service = AgentService(workspace)

    if args.command == "check":
        thresholds = (
            resolve_thresholds(load_json_file(Path(args.thresholds_file)))
            if args.thresholds_file
            else {}
        )
        context = ExecutionContext(
            target=build_target_config(args, workspace),
            workspace=workspace,
            thresholds=thresholds,
        )
        payload = service.check(context)
        dump_json_file(Path(args.output), payload)
        print(json.dumps(sanitize_payload(payload), ensure_ascii=False, indent=2))
        return

    if args.command == "check-k8s":
        store = ConnectionStore(workspace / "third-depend")
        config = store.load_cluster_config(args.config)
        payload = service.check_cluster(config)
        dump_json_file(Path(args.output), payload)
        print(json.dumps(sanitize_payload(payload), ensure_ascii=False, indent=2))
        return

    if args.command == "plan-fix":
        payload = load_json_file(Path(args.input))
        if payload.get("scope") == "k8s-cluster":
            raw_results = parse_cluster_check_results(payload)
        else:
            raw_results = parse_check_results(payload)
        plan = [item.to_dict() for item in service.build_fix_plan(raw_results)]
        dump_json_file(Path(args.output), {"fix_plan": plan})
        print(json.dumps(sanitize_payload({"fix_plan": plan}), ensure_ascii=False, indent=2))
        return

    if args.command == "apply-fix":
        context = ExecutionContext(target=build_target_config(args, workspace), workspace=workspace)
        payload = load_json_file(Path(args.input))
        fix_items = [FixPlanItem(**item) for item in payload.get("fix_plan", [])]
        results = [
            result.to_dict()
            for result in service.apply_fix(context, fix_items, confirm=args.confirm)
        ]
        dump_json_file(Path(args.output), {"results": results})
        print(json.dumps(sanitize_payload({"results": results}), ensure_ascii=False, indent=2))
        return

    if args.command == "apply-fix-cluster":
        if args.install_confirmed_tools and not args.check_result:
            raise ConfigurationError(
                "--install-confirmed-tools 需要同时提供 --check-result 以识别缺失工具与包管理器"
            )
        store = ConnectionStore(workspace / "third-depend")
        config = store.load_cluster_config(args.config)
        plan_payload = load_json_file(Path(args.input))
        fix_items = [FixPlanItem(**item) for item in plan_payload.get("fix_plan", [])]
        cluster_payload = (
            load_json_file(Path(args.check_result)) if args.check_result else {}
        )
        result = run_batch_fix(
            service,
            config,
            cluster_payload,
            fix_items,
            confirm=args.confirm,
            unattended=args.unattended,
            canary=args.canary,
            batch_size=args.batch_size,
            max_failure=args.max_failure,
            install_confirmed_tools=args.install_confirmed_tools,
        )
        dump_json_file(Path(args.output), result)
        print(json.dumps(sanitize_payload(result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
