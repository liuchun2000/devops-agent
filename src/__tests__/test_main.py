from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from argparse import Namespace
from unittest.mock import patch

from src.core.models import (
    CheckResult,
    CheckStatus,
    CommandResult,
    ExecutionContext,
    ExecutionMode,
    Severity,
    SuggestedFix,
    SuggestedFixStatus,
    TargetConfig,
    TargetRole,
)
from src.core.service import AgentService
from src.detectors.system import DEFAULT_COLLECTION_SCRIPT
from src.executors.base import BaseExecutor
from src.main import build_parser, build_target_config, main
from src.storage.connection_store import ConnectionStore


class FakeCheckExecutor(BaseExecutor):
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def run(self, command: str, timeout: int = 30) -> CommandResult:
        return CommandResult(
            command=command,
            return_code=0,
            stdout=json.dumps(self.payload),
            stderr="",
            duration_ms=1,
        )


class MainFlowTestCase(unittest.TestCase):
    def test_build_fix_plan(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "oplog").mkdir()
            (workspace / "experience").mkdir()
            for name in ("physical.exp", "vm.exp", "k8s.exp"):
                (workspace / "experience" / name).write_text("", encoding="utf-8")
            (workspace / "src/shell").mkdir(parents=True)
            service = AgentService(workspace)
            result = CheckResult(
                target="localhost",
                environment_type="physical",
                check_id="kernel.tcp_syncookies",
                status=CheckStatus.FAIL,
                severity=Severity.WARNING,
                summary="检查 TCP SYN cookies 是否启用",
                details={
                    "setting_key": "net.ipv4.tcp_syncookies",
                    "expected": "1",
                    "actual": "0",
                },
                suggested_fix=SuggestedFixStatus.TRUE,
                suggested_fix_details=SuggestedFix(
                    fix_id="fix-kernel.tcp_syncookies",
                    description="调整参数",
                    command_preview="sysctl -w net.ipv4.tcp_syncookies=1",
                    effect="立即生效",
                    impact="低风险",
                    can_auto_fix=True,
                ),
                can_auto_fix=True,
            )
            plan = service.build_fix_plan([result])
            self.assertEqual(len(plan), 1)
            self.assertEqual(plan[0].fix_id, "fix-enable-tcp-syncookies")

    def test_build_target_config_with_k8s_role(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            args = Namespace(
                connection_file=None,
                mode="ssh",
                target="10.0.0.1",
                user="root",
                port=22,
                password="secret",
                target_role="k8s-node",
            )
        target = build_target_config(args, Path(temp_dir))
        self.assertEqual(target.role, TargetRole.K8S_NODE)

    def test_check_applies_role_rules_and_consistent_environment_type(self) -> None:
        collected = {
            "hostname": "node-1",
            "os_type": "Linux",
            "os_version": "Ubuntu 22.04",
            "kernel_version": "5.15.0",
            "virtualization_type": "kvm",
            "target_role": "k8s-node",
            "cpu_usage_percent": 10,
            "memory_usage_percent": 20,
            "disk_usage_percent": 30,
            "network_default_interface": "eth0",
            "network_rx_bytes": 1,
            "network_tx_bytes": 2,
            "sysctl": {
                "net.ipv4.tcp_syncookies": "1",
                "net.ipv4.ip_forward": "0",
                "net.bridge.bridge-nf-call-iptables": "1",
                "net.bridge.bridge-nf-call-ip6tables": "1",
                "net.netfilter.nf_conntrack_tcp_be_liberal": "1",
            },
            "config_values": {},
            "vm_insights": {},
            "node_plugins": {
                "cni": {
                    "available": True,
                    "config_file": "/etc/cni/net.d/10-flannel.conflist",
                    "plugin": "flannel",
                    "cni_version": "0.3.1",
                    "pod_cidr": "",
                    "binaries": {"flannel": True, "loopback": True},
                },
                "cri": {
                    "available": True,
                    "runtime": "containerd",
                    "sandbox_image": "registry.k8s.io/pause:3.9",
                    "systemd_cgroup": True,
                    "socket_path": "/run/containerd/containerd.sock",
                    "config_file": "/etc/containerd/config.toml",
                },
                "kubelet": {
                    "available": True,
                    "config_file": "/var/lib/kubelet/config.yaml",
                    "cgroup_driver": "systemd",
                    "network_plugin": "cni",
                    "resolv_conf": "",
                    "pause_image": "registry.k8s.io/pause:3.9",
                    "runtime_endpoint": "unix:///run/containerd/containerd.sock",
                },
            },
            "gpu": {"present": False, "vendor": None, "devices": [], "driver_version": None},
            "network_link": {
                "interface": "eth0",
                "available": True,
                "speed_mbps": 10000,
                "duplex": "full",
                "link": True,
                "supported_max_mbps": 10000,
            },
            "network_bandwidth": {
                "interface": "eth0",
                "available": True,
                "interval_seconds": 1,
                "rx_rate_mbps": 1,
                "tx_rate_mbps": 2,
                "link_speed_mbps": 10000,
                "utilization_percent": 0.1,
            },
            "collection_errors": {},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            (workspace / "src/shell").mkdir(parents=True)
            shutil.copyfile(
                DEFAULT_COLLECTION_SCRIPT,
                workspace / "src/shell/collect_system_info.sh",
            )
            service = AgentService(workspace)
            context = ExecutionContext(
                target=TargetConfig(mode=ExecutionMode.SSH, role=TargetRole.K8S_NODE),
                workspace=workspace,
            )
            with patch(
                "src.core.service.build_executor",
                return_value=FakeCheckExecutor(collected),
            ):
                payload = service.check(context)

            self.assertEqual(payload["target_role"], "k8s-node")
            self.assertEqual(payload["environment_type"], "vm")
            # k8s-node 且在 VM 上：基础 10 + k8s 网络参数 3 + 节点插件 4，不含硬件巡检 5 条
            self.assertEqual(len(payload["results"]), 17)
            self.assertTrue(
                all(item["environment_type"] == "vm" for item in payload["results"])
            )
            logs = list((workspace / "oplog").glob("modify-check-*.log"))
            self.assertEqual(len(logs), 1)
            self.assertEqual(json.loads(logs[0].read_text())["target_role"], "k8s-node")

    def test_check_parser_accepts_thresholds_file(self) -> None:
        args = build_parser().parse_args(
            [
                "check",
                "--mode",
                "local",
                "--thresholds-file",
                "thresholds.json",
                "--output",
                "/tmp/devops-agent-check.json",
            ]
        )
        self.assertEqual(args.thresholds_file, "thresholds.json")

    def test_check_k8s_parser_and_example_config(self) -> None:
        args = build_parser().parse_args(
            [
                "check-k8s",
                "--config",
                "k8s-cluster.example.json",
                "--output",
                "/tmp/devops-agent-k8s-cluster.json",
            ]
        )
        self.assertEqual(args.command, "check-k8s")
        self.assertEqual(args.config, "k8s-cluster.example.json")
        workspace = Path(__file__).resolve().parent.parent.parent
        config = ConnectionStore(workspace / "third-depend").load_cluster_config(
            args.config
        )
        self.assertEqual(config.cluster_name, "prod-main")
        self.assertEqual(config.entry_mode, "master_ssh")
        self.assertEqual(config.node_scope, "none")
        self.assertIsNotNone(config.master)

    def test_plan_fix_dispatches_cluster_payload(self) -> None:
        node_result = {
            "target": "10.0.0.2",
            "environment_type": "physical",
            "check_id": "kernel.tcp_syncookies",
            "status": "fail",
            "severity": "warning",
            "summary": "检查 TCP SYN cookies 是否启用",
            "details": {
                "setting_key": "net.ipv4.tcp_syncookies",
                "expected": "1",
                "actual": "0",
            },
            "suggested_fix": "true",
            "suggested_fix_details": {
                "fix_id": "fix-kernel.tcp_syncookies",
                "description": "调整参数",
                "command_preview": "sysctl -w net.ipv4.tcp_syncookies=1",
                "effect": "立即生效",
                "impact": "低风险",
                "can_auto_fix": True,
            },
            "can_auto_fix": True,
        }
        cluster_payload = {
            "cluster": "prod-main",
            "scope": "k8s-cluster",
            "results": [],
            "nodes": [
                {
                    "name": "node-1",
                    "internal_ip": "10.0.0.2",
                    "api_ready": True,
                    "check": {"results": [node_result]},
                    "error": None,
                },
                {
                    "name": "node-2",
                    "internal_ip": "10.0.0.3",
                    "api_ready": False,
                    "check": None,
                    "error": {"code": "node_collection_failed", "message": "timeout"},
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "cluster.json"
            output_path = Path(temp_dir) / "plan.json"
            input_path.write_text(json.dumps(cluster_payload), encoding="utf-8")
            with patch.object(
                sys,
                "argv",
                ["main.py", "plan-fix", "--input", str(input_path), "--output", str(output_path)],
            ), patch("builtins.print"):
                main()
            plan = json.loads(output_path.read_text(encoding="utf-8"))["fix_plan"]
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["target"], "10.0.0.2")
        self.assertEqual(plan[0]["fix_id"], "fix-enable-tcp-syncookies")


    def test_apply_fix_cluster_parser_defaults(self) -> None:
        args = build_parser().parse_args(
            [
                "apply-fix-cluster",
                "--config",
                "k8s-cluster.example.json",
                "--input",
                "plan.json",
                "--output",
                "/tmp/devops-agent-batch.json",
            ]
        )
        self.assertEqual(args.command, "apply-fix-cluster")
        self.assertFalse(args.confirm)
        self.assertFalse(args.unattended)
        self.assertFalse(args.canary)
        self.assertEqual(args.batch_size, 0)
        self.assertEqual(args.max_failure, 1)
        self.assertFalse(args.install_confirmed_tools)

    def test_apply_fix_cluster_tool_install_requires_check_result(self) -> None:
        from src.core.exceptions import ConfigurationError

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "out.json"
            with patch.object(
                sys,
                "argv",
                [
                    "main.py",
                    "apply-fix-cluster",
                    "--config",
                    "k8s-cluster.example.json",
                    "--input",
                    "plan.json",
                    "--output",
                    str(output_path),
                    "--confirm",
                    "--install-confirmed-tools",
                ],
            ), self.assertRaises(ConfigurationError):
                main()

    def test_apply_fix_cluster_dispatches_batch_runner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "cluster.json"
            config_path.write_text(
                json.dumps(
                    {
                        "cluster_name": "prod-main",
                        "node_ssh_template": {"user": "root"},
                    }
                ),
                encoding="utf-8",
            )
            plan_path = root / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "fix_plan": [
                            {
                                "fix_id": "fix-enable-tcp-syncookies",
                                "check_id": "kernel.tcp_syncookies",
                                "target": "10.0.0.2",
                                "command": "true",
                                "effect": "启用 SYN cookies",
                                "impact": "低风险",
                                "failure_handling": "停止",
                                "risk_level": "low",
                                "backup_files": [],
                                "rollback_command": "",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            output_path = root / "out.json"
            summary = {"scope": "k8s-cluster", "summary": {"executed_nodes": 1}}
            with patch("src.main.run_batch_fix", return_value=summary) as batch_fix:
                with patch.object(
                    sys,
                    "argv",
                    [
                        "main.py",
                        "apply-fix-cluster",
                        "--config",
                        str(config_path),
                        "--input",
                        str(plan_path),
                        "--output",
                        str(output_path),
                        "--confirm",
                        "--unattended",
                        "--canary",
                        "--batch-size",
                        "2",
                        "--max-failure",
                        "3",
                    ],
                ), patch("builtins.print"):
                    main()
            self.assertEqual(json.loads(output_path.read_text()), summary)
            kwargs = batch_fix.call_args.kwargs
            self.assertTrue(kwargs["confirm"])
            self.assertTrue(kwargs["unattended"])
            self.assertTrue(kwargs["canary"])
            self.assertEqual(kwargs["batch_size"], 2)
            self.assertEqual(kwargs["max_failure"], 3)
            self.assertFalse(kwargs["install_confirmed_tools"])


if __name__ == "__main__":
    unittest.main()
