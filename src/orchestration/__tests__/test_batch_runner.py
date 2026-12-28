from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.core.exceptions import FixPlanError
from src.core.models import (
    CommandResult,
    FixPlanItem,
    K8sClusterConfig,
    RiskLevel,
)
from src.core.service import AgentService
from src.executors.base import BaseExecutor
from src.orchestration.batch_runner import run_batch_fix
from src.remediations.fixes import REMEDIATIONS

FIX_CASES = {
    "low": ("net.ipv4.tcp_syncookies", "fix-enable-tcp-syncookies"),
    "low2": ("net.netfilter.nf_conntrack_tcp_be_liberal", "fix-enable-conntrack-tcp-be-liberal"),
    "medium": (
        "net.bridge.bridge-nf-call-iptables",
        "fix-enable-bridge-nf-call-iptables",
    ),
    "high": ("net.ipv4.ip_forward", "fix-disable-ip-forward"),
}


def make_item(target: str, case: str = "low") -> FixPlanItem:
    setting_key, fix_id = FIX_CASES[case]
    definition = REMEDIATIONS[setting_key]
    return FixPlanItem(
        fix_id=fix_id,
        check_id=definition.check_id,
        target=target,
        command=definition.command,
        effect=definition.effect,
        impact=definition.impact,
        failure_handling=definition.failure_handling,
        risk_level=definition.risk_level,
        backup_files=list(definition.backup_files),
        rollback_command="sudo sh -c 'true'",
    )


class RecordingExecutor(BaseExecutor):
    def __init__(
        self,
        host: str,
        calls: list[tuple[str, str, int]],
        fail_hosts: set[str],
        fail_tokens: tuple[str, ...],
    ) -> None:
        self.host = host
        self.calls = calls
        self.fail_hosts = fail_hosts
        self.fail_tokens = fail_tokens

    def run(self, command: str, timeout: int = 30) -> CommandResult:
        self.calls.append((self.host, command, timeout))
        failed = self.host in self.fail_hosts or any(
            token in command for token in self.fail_tokens
        )
        return CommandResult(
            command=command,
            return_code=1 if failed else 0,
            stdout="" if failed else "ok",
            stderr="failed" if failed else "",
            duration_ms=1,
        )


class BatchRunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self._temp_dir.name)
        (self.workspace / "oplog").mkdir()
        (self.workspace / "experience").mkdir()
        for name in ("physical.exp", "vm.exp", "k8s-node.exp"):
            (self.workspace / "experience" / name).write_text("", encoding="utf-8")
        self.service = AgentService(self.workspace)
        self.config = K8sClusterConfig(
            cluster_name="prod-main",
            node_scope="explicit",
            node_ssh_template={"user": "root"},
            tool_whitelist={},
        )
        self.calls: list[tuple[str, str, int]] = []
        self.fail_hosts: set[str] = set()
        self.fail_tokens: tuple[str, ...] = ()
        self.executor_patch = mock.patch(
            "src.core.service.build_executor",
            side_effect=self._build_executor,
        )
        self.executor_patch.start()
        self.addCleanup(self.executor_patch.stop)
        self.addCleanup(self._temp_dir.cleanup)

    def _build_executor(self, context):
        return RecordingExecutor(
            context.target.host, self.calls, self.fail_hosts, self.fail_tokens
        )

    def _run(self, plan: list[FixPlanItem], cluster_payload=None, **kwargs):
        kwargs.setdefault("confirm", True)
        return run_batch_fix(
            self.service,
            self.config,
            cluster_payload or {},
            plan,
            **kwargs,
        )

    def test_batch_requires_confirm(self) -> None:
        with self.assertRaises(FixPlanError):
            self._run([make_item("10.0.0.2")], confirm=False)
        self.assertEqual(self.calls, [])

    def test_batch_rejects_tampered_plan_before_execution(self) -> None:
        item = make_item("10.0.0.2")
        item.command = f"{item.command} && echo tampered"
        with self.assertRaises(FixPlanError) as caught:
            self._run([item])
        self.assertIn("allowlist-denied", str(caught.exception))
        self.assertEqual(self.calls, [])
        self.assertEqual(list((self.workspace / "oplog").glob("modify-*.log")), [])

    def test_batch_routes_items_by_target_and_aggregates(self) -> None:
        plan = [make_item("10.0.0.2"), make_item("10.0.0.3")]
        result = self._run(plan)
        self.assertEqual(result["scope"], "k8s-cluster")
        self.assertEqual(result["run_mode"], "batch")
        summary = result["summary"]
        self.assertEqual(summary["total_nodes"], 2)
        self.assertEqual(summary["executed_nodes"], 2)
        self.assertEqual(summary["success_nodes"], 2)
        self.assertEqual(summary["failed_nodes"], 0)
        self.assertEqual(summary["skipped_nodes"], 0)
        self.assertEqual(summary["pending_nodes"], 0)
        self.assertEqual(summary["total_items"], 2)
        self.assertEqual(summary["executed_items"], 2)
        self.assertEqual(summary["failed_items"], 0)
        self.assertEqual(
            {host for host, _, _ in self.calls}, {"10.0.0.2", "10.0.0.3"}
        )
        for _, command, _ in self.calls:
            self.assertTrue(command.startswith("sudo -S -p '' sh -c "), command)
        for node in result["nodes"]:
            self.assertEqual(node["status"], "success")
            self.assertEqual(len(node["items"]), 1)
            item = node["items"][0]
            self.assertTrue(item["success"])
            self.assertEqual(item["risk_level"], "low")
            self.assertEqual(item["rollback_command"], "sudo sh -c 'true'")
            self.assertTrue(item["backup_files"])
        batch_logs = list(
            (self.workspace / "oplog").glob("modify-apply-fix-batch-*.log")
        )
        self.assertEqual(len(batch_logs), 1)
        log = json.loads(batch_logs[0].read_text(encoding="utf-8"))
        self.assertEqual(log["action"], "apply-fix-cluster")
        self.assertEqual(log["summary"]["success_nodes"], 2)
        # 每个节点的修复日志不能被同秒覆盖，批量执行保留完整审计记录。
        self.assertEqual(
            len(list((self.workspace / "oplog").glob("modify-fix-*.log"))), 2
        )

    def test_unattended_skips_non_low_risk_items(self) -> None:
        plan = [
            make_item("10.0.0.2", "low"),
            make_item("10.0.0.2", "medium"),
            make_item("10.0.0.3", "high"),
        ]
        result = self._run(plan, unattended=True)
        self.assertEqual(result["run_mode"], "unattended")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            [item["fix_id"] for item in result["skipped_items"]],
            ["fix-enable-bridge-nf-call-iptables", "fix-disable-ip-forward"],
        )
        self.assertTrue(
            all(
                item["reason"] == "risk_level_not_allowed"
                for item in result["skipped_items"]
            )
        )
        nodes = {node["target"]: node for node in result["nodes"]}
        self.assertEqual(nodes["10.0.0.2"]["status"], "success")
        self.assertEqual(len(nodes["10.0.0.2"]["items"]), 1)
        self.assertEqual(nodes["10.0.0.3"]["status"], "skipped")
        summary = result["summary"]
        self.assertEqual(summary["total_nodes"], 2)
        self.assertEqual(summary["success_nodes"], 1)
        self.assertEqual(summary["skipped_nodes"], 1)
        self.assertEqual(summary["executed_items"], 1)
        self.assertEqual(summary["skipped_items"], 2)
        self.assertEqual(summary["pending_items"], 0)

    def test_canary_failure_stops_remaining_nodes(self) -> None:
        plan = [
            make_item("10.0.0.2"),
            make_item("10.0.0.3"),
            make_item("10.0.0.4"),
        ]
        self.fail_hosts = {"10.0.0.2"}
        result = self._run(plan, canary=True)
        self.assertEqual([host for host, _, _ in self.calls], ["10.0.0.2"])
        nodes = {node["target"]: node for node in result["nodes"]}
        self.assertEqual(nodes["10.0.0.2"]["status"], "failed")
        self.assertEqual(nodes["10.0.0.2"]["error"]["code"], "fix_failed")
        self.assertEqual(nodes["10.0.0.3"]["status"], "pending")
        self.assertEqual(nodes["10.0.0.4"]["status"], "pending")
        self.assertEqual(
            [item["target"] for item in result["pending_items"]],
            ["10.0.0.3", "10.0.0.4"],
        )
        self.assertEqual(result["summary"]["failed_nodes"], 1)
        self.assertEqual(result["summary"]["pending_nodes"], 2)
        self.assertEqual(result["summary"]["pending_items"], 2)

    def test_canary_success_continues_remaining_nodes(self) -> None:
        plan = [
            make_item("10.0.0.2"),
            make_item("10.0.0.3"),
            make_item("10.0.0.4"),
        ]
        result = self._run(plan, canary=True)
        self.assertEqual(
            [host for host, _, _ in self.calls],
            ["10.0.0.2", "10.0.0.3", "10.0.0.4"],
        )
        self.assertEqual(result["summary"]["success_nodes"], 3)
        self.assertEqual(result["summary"]["pending_nodes"], 0)

    def test_max_failure_and_pending_items_on_failed_node(self) -> None:
        plan = [
            make_item("10.0.0.2", "low"),
            make_item("10.0.0.2", "low2"),
            make_item("10.0.0.3"),
            make_item("10.0.0.4"),
        ]
        self.fail_hosts = {"10.0.0.3"}
        self.fail_tokens = ("net.ipv4.tcp_syncookies",)
        result = self._run(plan, batch_size=2, max_failure=2)
        nodes = {node["target"]: node for node in result["nodes"]}
        self.assertEqual(nodes["10.0.0.2"]["status"], "failed")
        self.assertEqual(len(nodes["10.0.0.2"]["items"]), 1)
        self.assertEqual(nodes["10.0.0.3"]["status"], "failed")
        self.assertEqual(nodes["10.0.0.4"]["status"], "pending")
        pending = {(item["target"], item["fix_id"]) for item in result["pending_items"]}
        self.assertEqual(
            pending,
            {
                ("10.0.0.2", "fix-enable-conntrack-tcp-be-liberal"),
                ("10.0.0.4", "fix-enable-tcp-syncookies"),
            },
        )
        summary = result["summary"]
        self.assertEqual(summary["failed_nodes"], 2)
        self.assertEqual(summary["pending_nodes"], 1)
        self.assertEqual(summary["failed_items"], 2)
        self.assertEqual(summary["executed_items"], 2)
        self.assertEqual(summary["pending_items"], 2)

    def _cluster_payload(self):
        return {
            "nodes": [
                {
                    "name": "node-1",
                    "internal_ip": "10.0.0.2",
                    "check": {
                        "target": "10.0.0.2",
                        "system_info": {
                            "os_profile": {"package_manager": "apt-get"},
                            "tools": {
                                "ethtool": False,
                                "smartctl": False,
                                "nvidia-smi": False,
                                "dmidecode": True,
                            },
                        },
                    },
                }
            ]
        }

    def test_tool_install_requires_flag_and_whitelist(self) -> None:
        self.config.tool_whitelist = {
            "ethtool": True,
            "smartctl": False,
            "nvidia-smi": True,
            "dmidecode": True,
        }
        plan = [make_item("10.0.0.2")]
        result = self._run(
            plan,
            cluster_payload=self._cluster_payload(),
            install_confirmed_tools=True,
        )
        commands = [command for _, command, _ in self.calls]
        self.assertEqual(
            commands[0], "sudo -S -p '' apt-get install -y ethtool"
        )
        self.assertTrue(commands[1].startswith("sudo -S -p '' sh -c "))

        tool_summary = result["tool_install"]
        self.assertTrue(tool_summary["enabled"])
        self.assertEqual(
            [entry["tool"] for entry in tool_summary["installed"]], ["ethtool"]
        )
        skipped = {
            entry.get("tool"): entry["reason"] for entry in tool_summary["skipped"]
        }
        self.assertEqual(skipped.get("smartctl"), "not_confirmed")
        self.assertEqual(skipped.get("nvidia-smi"), "manual_install_required")
        self.assertNotIn("dmidecode", skipped)
        self.assertEqual(tool_summary["failed"], [])

        calls_before = len(self.calls)
        disabled = self._run(
            [make_item("10.0.0.2")],
            cluster_payload=self._cluster_payload(),
            install_confirmed_tools=False,
        )
        self.assertFalse(disabled["tool_install"]["enabled"])
        self.assertEqual(len(self.calls) - calls_before, 1)
        self.assertFalse(
            any("apt-get" in command for _, command, _ in self.calls[calls_before:])
        )

    def test_tool_install_failure_does_not_abort_fixes(self) -> None:
        self.config.tool_whitelist = {"ethtool": True}
        self.fail_tokens = ("apt-get install",)
        result = self._run(
            [make_item("10.0.0.2")],
            cluster_payload=self._cluster_payload(),
            install_confirmed_tools=True,
        )
        tool_summary = result["tool_install"]
        self.assertEqual(tool_summary["installed"], [])
        self.assertEqual(len(tool_summary["failed"]), 1)
        self.assertEqual(tool_summary["failed"][0]["tool"], "ethtool")
        self.assertEqual(tool_summary["failed"][0]["reason"], "install_failed")
        self.assertEqual(result["nodes"][0]["status"], "success")

    def test_node_target_resolution_error_marks_node_failed(self) -> None:
        self.config.node_credential_exceptions = {"10.0.0.2": "missing.connection.json"}
        result = self._run([make_item("10.0.0.2")])
        node = result["nodes"][0]
        self.assertEqual(node["status"], "failed")
        self.assertEqual(node["error"]["code"], "node_config_error")
        self.assertEqual(self.calls, [])
        self.assertEqual(result["summary"]["pending_items"], 1)


if __name__ == "__main__":
    unittest.main()
