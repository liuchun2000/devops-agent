from __future__ import annotations

import unittest
from pathlib import Path

from src.checks.physical.extended_checks import (
    BandwidthUsageCheck,
    GPUHealthCheck,
    NetworkLinkCheck,
)
from src.checks.physical.hardware_checks import (
    HardwareCpuMceCheck,
    HardwareInventoryCheck,
    HardwareIpmiCheck,
    HardwareMemoryEccCheck,
    HardwareSmartCheck,
)
from src.core.models import (
    CheckStatus,
    ExecutionContext,
    ExecutionMode,
    SuggestedFixStatus,
    SystemInfo,
    TargetConfig,
)


def _context(thresholds: dict | None = None, tool_whitelist: dict | None = None) -> ExecutionContext:
    return ExecutionContext(
        target=TargetConfig(mode=ExecutionMode.LOCAL),
        workspace=Path("."),
        thresholds=thresholds or {},
        tool_whitelist=tool_whitelist or {},
    )


def _system_info(**overrides: object) -> SystemInfo:
    info = SystemInfo(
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
        tools={
            "nvidia-smi": True,
            "rocm-smi": True,
            "ethtool": True,
            "smartctl": True,
            "ipmitool": True,
            "dmidecode": True,
            "lspci": True,
        },
    )
    for key, value in overrides.items():
        setattr(info, key, value)
    return info


class GPUHealthCheckTestCase(unittest.TestCase):
    def test_no_gpu_passes_without_error(self) -> None:
        info = _system_info(gpu={"present": False, "vendor": None, "devices": []})
        result = GPUHealthCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.PASS)
        self.assertFalse(result.details["gpu_present"])
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.FALSE)

    def test_gpu_thresholds_warn_and_fail(self) -> None:
        device = {
            "index": 0,
            "name": "NVIDIA A100",
            "temperature_celsius": 85,
            "memory_usage_percent": 80,
            "ecc_uncorrected": 0,
        }
        info = _system_info(gpu={"present": True, "vendor": "nvidia", "devices": [device]})
        result = GPUHealthCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.WARN)

        device["memory_usage_percent"] = 96
        result = GPUHealthCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.FAIL)

        device["memory_usage_percent"] = 80
        device["ecc_uncorrected"] = 1
        result = GPUHealthCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.FAIL)

    def test_gpu_threshold_override_and_tool_confirmation(self) -> None:
        device = {
            "index": 0,
            "name": "NVIDIA A100",
            "temperature_celsius": 85,
            "memory_usage_percent": 50,
            "ecc_uncorrected": 0,
        }
        info = _system_info(gpu={"present": True, "vendor": "nvidia", "devices": [device]})
        context = _context(
            thresholds={"gpu_temperature_celsius": {"warn": 70.0, "fail": 80.0}}
        )
        result = GPUHealthCheck().run(context, info)
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertEqual(result.details["thresholds"]["temperature_celsius"]["warn"], 70.0)

        info = _system_info(tools={"nvidia-smi": False, "rocm-smi": False})
        info.collection_errors = {"gpu": "missing_tool:nvidia-smi"}
        context = _context(tool_whitelist={"nvidia-smi": True})
        result = GPUHealthCheck().run(context, info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertTrue(result.details["tool_confirmation"]["tool_whitelist"]["nvidia-smi"]["confirmed"])
        self.assertIn("不自动安装", result.summary)


class NetworkLinkCheckTestCase(unittest.TestCase):
    def test_link_ok_downgrade_and_down(self) -> None:
        link = {
            "interface": "eth0",
            "available": True,
            "speed_mbps": 10000,
            "duplex": "full",
            "link": True,
            "supported_max_mbps": 10000,
        }
        info = _system_info(network_link=link)
        self.assertEqual(NetworkLinkCheck().run(_context(), info).status, CheckStatus.PASS)

        link["speed_mbps"] = 1000
        result = NetworkLinkCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.WARN)

        link["speed_mbps"] = 10000
        link["link"] = False
        result = NetworkLinkCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertIn("链路未 up", result.summary)

    def test_missing_ethtool_reports_confirmation(self) -> None:
        info = _system_info(
            tools={"ethtool": False},
            network_link={"interface": "eth0", "available": False},
        )
        info.collection_errors = {"network_link": "missing_tool:ethtool"}
        result = NetworkLinkCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(
            result.details["tool_confirmation"]["missing_tools"], ["ethtool"]
        )
        self.assertIn("tool_whitelist.ethtool=true", result.summary)

    def test_unsupported_ethtool_is_unknown_not_normal(self) -> None:
        info = _system_info(network_link={"interface": "eth0", "available": False})
        info.collection_errors = {"network_link": "ethtool_unsupported"}
        result = NetworkLinkCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.details["collection_error"], "ethtool_unsupported")


class BandwidthUsageCheckTestCase(unittest.TestCase):
    def test_bandwidth_thresholds_and_override(self) -> None:
        facts = {
            "interface": "eth0",
            "available": True,
            "interval_seconds": 1,
            "rx_rate_mbps": 1000,
            "tx_rate_mbps": 500,
            "link_speed_mbps": 10000,
            "utilization_percent": 85.0,
        }
        info = _system_info(network_bandwidth=facts)
        self.assertEqual(BandwidthUsageCheck().run(_context(), info).status, CheckStatus.WARN)

        facts["utilization_percent"] = 95.0
        self.assertEqual(BandwidthUsageCheck().run(_context(), info).status, CheckStatus.FAIL)

        facts["utilization_percent"] = 65.0
        context = _context(
            thresholds={"bandwidth_usage_percent": {"warn": 50.0, "fail": 60.0}}
        )
        result = BandwidthUsageCheck().run(context, info)
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertEqual(result.details["thresholds"], {"warn": 50.0, "fail": 60.0})

    def test_sampling_failure_or_unknown_speed_is_error(self) -> None:
        info = _system_info(network_bandwidth={"interface": "eth0", "available": False})
        info.collection_errors = {"network_bandwidth": "sampling_unavailable"}
        result = BandwidthUsageCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)

        info = _system_info(
            network_bandwidth={
                "interface": "eth0",
                "available": True,
                "utilization_percent": None,
            }
        )
        result = BandwidthUsageCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.details["collection_error"], "link_speed_unavailable")


class HardwareChecksTestCase(unittest.TestCase):
    def test_inventory_pass_and_missing_tool_hint(self) -> None:
        info = _system_info(
            hardware={
                "inventory": {
                    "available": True,
                    "manufacturer": "Dell Inc.",
                    "product_name": "PowerEdge R750",
                    "bios_version": "1.2.3",
                }
            }
        )
        result = HardwareInventoryCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.PASS)
        self.assertIn("PowerEdge R750", result.summary)

        info = _system_info(tools={"dmidecode": False}, hardware={"inventory": {"available": False}})
        info.collection_errors = {"hardware.inventory": "missing_tool:dmidecode"}
        result = HardwareInventoryCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(result.details["tool_confirmation"]["missing_tools"], ["dmidecode"])

    def test_smart_health_reallocated_and_temperature(self) -> None:
        disk = {
            "device": "/dev/sda",
            "health": "passed",
            "temperature_celsius": 35,
            "reallocated_sectors": 0,
            "media_errors": 0,
        }
        info = _system_info(hardware={"storage_smart": {"available": True, "disks": [disk]}})
        self.assertEqual(HardwareSmartCheck().run(_context(), info).status, CheckStatus.PASS)

        disk["reallocated_sectors"] = 3
        self.assertEqual(HardwareSmartCheck().run(_context(), info).status, CheckStatus.FAIL)

        disk["reallocated_sectors"] = 0
        disk["health"] = "failed"
        self.assertEqual(HardwareSmartCheck().run(_context(), info).status, CheckStatus.FAIL)

        disk["health"] = "passed"
        disk["temperature_celsius"] = 46
        self.assertEqual(HardwareSmartCheck().run(_context(), info).status, CheckStatus.WARN)

        disk["temperature_celsius"] = 56
        self.assertEqual(HardwareSmartCheck().run(_context(), info).status, CheckStatus.FAIL)

        disk["temperature_celsius"] = 35
        context = _context(
            thresholds={"hdd_temperature_celsius": {"warn": 30.0, "fail": 40.0}}
        )
        result = HardwareSmartCheck().run(context, info)
        self.assertEqual(result.status, CheckStatus.WARN)
        self.assertEqual(result.details["thresholds"]["temperature_celsius"]["warn"], 30.0)

    def test_smart_missing_tool_reports_confirmation(self) -> None:
        info = _system_info(
            tools={"smartctl": False},
            hardware={"storage_smart": {"available": False, "disks": []}},
        )
        info.collection_errors = {"hardware.storage_smart": "missing_tool:smartctl"}
        result = HardwareSmartCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(result.details["tool_confirmation"]["missing_tools"], ["smartctl"])

    def test_memory_ecc_status(self) -> None:
        info = _system_info(
            hardware={"memory_ecc": {"available": True, "corrected_total": 0, "uncorrected_total": 0}}
        )
        self.assertEqual(HardwareMemoryEccCheck().run(_context(), info).status, CheckStatus.PASS)

        info.hardware["memory_ecc"]["corrected_total"] = 2
        self.assertEqual(HardwareMemoryEccCheck().run(_context(), info).status, CheckStatus.WARN)

        info.hardware["memory_ecc"]["uncorrected_total"] = 1
        self.assertEqual(HardwareMemoryEccCheck().run(_context(), info).status, CheckStatus.FAIL)

        info = _system_info(hardware={"memory_ecc": {"available": False}})
        info.collection_errors = {"hardware.memory_ecc": "edac_unavailable"}
        result = HardwareMemoryEccCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)

    def test_cpu_mce_status(self) -> None:
        info = _system_info(
            hardware={"cpu_mce": {"available": True, "corrected_errors": 0, "dmesg_mce_events": 0}}
        )
        self.assertEqual(HardwareCpuMceCheck().run(_context(), info).status, CheckStatus.PASS)

        info.hardware["cpu_mce"]["dmesg_mce_events"] = 1
        self.assertEqual(HardwareCpuMceCheck().run(_context(), info).status, CheckStatus.WARN)

        info = _system_info(hardware={"cpu_mce": {"available": False}})
        info.collection_errors = {"hardware.cpu_mce": "mce_unavailable"}
        result = HardwareCpuMceCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)

    def test_ipmi_normal_and_abnormal(self) -> None:
        info = _system_info(
            hardware={
                "ipmi": {
                    "available": True,
                    "sensors_total": 4,
                    "abnormal_count": 0,
                    "abnormal_sensors": [],
                }
            }
        )
        self.assertEqual(HardwareIpmiCheck().run(_context(), info).status, CheckStatus.PASS)

        info.hardware["ipmi"].update(
            {
                "abnormal_count": 1,
                "abnormal_sensors": [{"name": "FAN1", "status": "cr", "reading": "0"}],
            }
        )
        result = HardwareIpmiCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertIn("1 个非正常传感器", result.summary)

        info = _system_info(tools={"ipmitool": False}, hardware={"ipmi": {"available": False}})
        info.collection_errors = {"hardware.ipmi": "missing_tool:ipmitool"}
        result = HardwareIpmiCheck().run(_context(), info)
        self.assertEqual(result.status, CheckStatus.ERROR)
        self.assertEqual(result.suggested_fix, SuggestedFixStatus.UNKNOWN)
        self.assertEqual(result.details["tool_confirmation"]["missing_tools"], ["ipmitool"])


if __name__ == "__main__":
    unittest.main()
