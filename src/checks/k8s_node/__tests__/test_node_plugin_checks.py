from __future__ import annotations

import copy
import unittest
from pathlib import Path

from src.checks.k8s_node.node_plugin_checks import (
    CNIPluginConfigCheck,
    CRISandboxImageCheck,
    CRISystemdCgroupCheck,
    KubeletRuntimeSocketCheck,
)
from src.core.models import (
    CheckStatus,
    ExecutionContext,
    ExecutionMode,
    SuggestedFixStatus,
    SystemInfo,
    TargetConfig,
)


def _plugins() -> dict:
    return {
        "cni": {
            "available": True,
            "config_file": "/etc/cni/net.d/10-flannel.conflist",
            "plugin": "flannel",
            "cni_version": "0.3.1",
            "pod_cidr": "10.244.0.0/16",
            "binaries": {"flannel": True, "loopback": True, "portmap": True},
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
            "resolv_conf": "/run/systemd/resolve/resolv.conf",
            "pause_image": "registry.k8s.io/pause:3.9",
            "runtime_endpoint": "unix:///run/containerd/containerd.sock",
        },
    }


def _system_info(plugins: dict | None = None) -> SystemInfo:
    return SystemInfo(
        hostname="node-1",
        os_type="Linux",
        os_version="Ubuntu 22.04",
        kernel_version="5.15.0",
        virtualization_type="physical",
        target_role="k8s-node",
        cpu_usage_percent=10.0,
        memory_usage_percent=20.0,
        disk_usage_percent=30.0,
        network_default_interface="eth0",
        network_rx_bytes=1,
        network_tx_bytes=2,
        sysctl={},
        node_plugins=plugins if plugins is not None else _plugins(),
    )


def _context_payload() -> ExecutionContext:
    return ExecutionContext(
        target=TargetConfig(mode=ExecutionMode.LOCAL), workspace=Path(".")
    )


class NodePluginChecksTestCase(unittest.TestCase):
    def test_consistent_config_passes_all_rules(self) -> None:
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL),
            workspace=Path("."),
            cluster_facts={"pod_cidr": "10.244.0.0/16"},
        )
        info = _system_info()
        for check in (
            CNIPluginConfigCheck(),
            CRISystemdCgroupCheck(),
            CRISandboxImageCheck(),
            KubeletRuntimeSocketCheck(),
        ):
            result = check.run(context, info)
            self.assertEqual(result.status, CheckStatus.PASS, check.check_id)
            self.assertEqual(result.suggested_fix, SuggestedFixStatus.FALSE)
            self.assertFalse(result.can_auto_fix)
        cni_result = CNIPluginConfigCheck().run(context, info)
        self.assertEqual(cni_result.details["pod_cidr_check"], "match")

    def test_cni_network_plugin_and_binary_mismatch_fail(self) -> None:
        plugins = _plugins()
        plugins["kubelet"]["network_plugin"] = "kubenet"
        plugins["cni"]["binaries"]["flannel"] = False
        result = CNIPluginConfigCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertEqual(result.details["missing_binaries"], ["flannel"])
        self.assertIn("kubenet", result.summary)

    def test_cni_pod_cidr_mismatch_warns_and_standalone_marks_unknown(self) -> None:
        plugins = _plugins()
        plugins["cni"]["pod_cidr"] = "10.245.0.0/16"
        context = ExecutionContext(
            target=TargetConfig(mode=ExecutionMode.LOCAL),
            workspace=Path("."),
            cluster_facts={"pod_cidr": "10.244.0.0/16"},
        )
        result = CNIPluginConfigCheck().run(context, _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.WARN)
        self.assertEqual(result.details["pod_cidr_check"], "mismatch")

        standalone = CNIPluginConfigCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(standalone.status, CheckStatus.PASS)
        self.assertEqual(
            standalone.details["pod_cidr_check"], "cluster_pod_cidr_unavailable"
        )

    def test_cgroup_driver_mismatch_fails(self) -> None:
        plugins = _plugins()
        plugins["cri"]["systemd_cgroup"] = False
        result = CRISystemdCgroupCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertFalse(result.details["cri_systemd_cgroup"])

        plugins = _plugins()
        plugins["kubelet"]["cgroup_driver"] = "cgroupfs"
        result = CRISystemdCgroupCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertEqual(result.details["kubelet_cgroup_driver"], "cgroupfs")

    def test_incomplete_cgroup_facts_return_unknown(self) -> None:
        plugins = _plugins()
        plugins["cri"]["systemd_cgroup"] = None
        result = CRISystemdCgroupCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(result.details["collection_error"], "incomplete_node_plugin_facts")

    def test_sandbox_image_mismatch_fails_and_missing_pause_is_unknown(self) -> None:
        plugins = _plugins()
        plugins["cri"]["sandbox_image"] = "registry.k8s.io/pause:3.8"
        result = CRISandboxImageCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.FAIL)

        plugins = _plugins()
        plugins["kubelet"]["pause_image"] = ""
        result = CRISandboxImageCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(result.details["missing_fields"], ["kubelet.pause_image"])

    def test_runtime_socket_normalizes_unix_scheme_and_var_run(self) -> None:
        plugins = _plugins()
        plugins["cri"]["socket_path"] = "/var/run/containerd/containerd.sock"
        plugins["kubelet"]["runtime_endpoint"] = "unix:///run/containerd/containerd.sock"
        result = KubeletRuntimeSocketCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.PASS)

        plugins = _plugins()
        plugins["cri"]["socket_path"] = "/var/run/crio/crio.sock"
        result = KubeletRuntimeSocketCheck().run(_context_payload(), _system_info(plugins))
        self.assertEqual(result.status, CheckStatus.FAIL)

    def test_collection_error_returns_unknown_for_all_rules(self) -> None:
        info = _system_info()
        info.collection_errors = {"cri": "cri_config_unavailable"}
        for check in (
            CRISystemdCgroupCheck(),
            CRISandboxImageCheck(),
            KubeletRuntimeSocketCheck(),
        ):
            result = check.run(_context_payload(), info)
            self.assertEqual(result.status, CheckStatus.ERROR)
            self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
            self.assertIn("cri_config_unavailable", result.details["collection_error"])

        info = _system_info(copy.deepcopy({}))
        info.collection_errors = {"cni": "cni_config_unavailable"}
        result = CNIPluginConfigCheck().run(_context_payload(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
