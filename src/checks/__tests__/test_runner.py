from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.runner import build_checks_for_role, run_checks
from src.core.exceptions import ExecutionError
from src.core.models import (
    CheckStatus,
    ExecutionContext,
    ExecutionMode,
    SuggestedFixStatus,
    SystemInfo,
    TargetConfig,
    TargetRole,
)


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(".")
        )
        self.system_info = SystemInfo(
            hostname="node-1",
            os_type="Linux",
            os_version="Ubuntu 22.04",
            kernel_version="5.15.0",
            virtualization_type="physical",
            target_role="physical",
            cpu_usage_percent=10.0,
            memory_usage_percent=20.0,
            disk_usage_percent=30.0,
            network_default_interface="eth0",
            network_rx_bytes=1,
            network_tx_bytes=2,
            sysctl={},
        )

    def test_role_selects_checks(self) -> None:
        physical_ids = {check.check_id for check in build_checks_for_role(TargetRole.PHYSICAL)}
        vm_ids = {check.check_id for check in build_checks_for_role(TargetRole.VM)}
        self.assertEqual(len(physical_ids), 15)
        self.assertEqual(len(vm_ids), 10)
        self.assertIn("resource.partition_usage", physical_ids)
        self.assertIn("resource.gpu_health", physical_ids)
        self.assertIn("resource.network_link", physical_ids)
        self.assertIn("resource.bandwidth_usage", physical_ids)
        self.assertIn("hardware.smart", physical_ids)
        self.assertNotIn("hardware.smart", vm_ids)
        k8s_ids = {check.check_id for check in build_checks_for_role(TargetRole.K8S_NODE)}
        self.assertEqual(len(k8s_ids), 22)
        self.assertIn("k8s.bridge_nf_call_iptables", k8s_ids)
        self.assertIn("k8s.conntrack_tcp_be_liberal", k8s_ids)
        self.assertIn("k8s.cni_plugin_config", k8s_ids)
        self.assertIn("k8s.cri_systemd_cgroup", k8s_ids)
        self.assertIn("k8s.cri_sandbox_image", k8s_ids)
        self.assertIn("k8s.kubelet_runtime_socket", k8s_ids)

    def test_vm_detected_environment_filters_hardware_checks(self) -> None:
        vm_filtered = {
            check.check_id
            for check in build_checks_for_role(TargetRole.K8S_NODE, environment_type="vm")
        }
        self.assertEqual(len(vm_filtered), 17)
        self.assertNotIn("hardware.inventory", vm_filtered)
        self.assertIn("resource.gpu_health", vm_filtered)
        self.assertIn("k8s.cni_plugin_config", vm_filtered)

    def test_run_checks_keeps_detected_environment_type_on_error(self) -> None:
        self.system_info.virtualization_type = "kvm"
        check = build_checks_for_role(TargetRole.PHYSICAL)[0]
        check.run = lambda context, system_info: (_ for _ in ()).throw(
            ExecutionError("unexpected failure")
        )
        results = run_checks([check], self.context, self.system_info)
        self.assertEqual(results[0].status, CheckStatus.ERROR)
        self.assertEqual(results[0].environment_type, "vm")
        self.assertEqual(results[0].suggested_fix, SuggestedFixStatus.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
