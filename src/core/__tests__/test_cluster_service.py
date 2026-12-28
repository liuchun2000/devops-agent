from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.exceptions import ConfigurationError
from src.core.models import (
    CommandResult,
    K8sClusterConfig,
)
from src.core.service import AgentService, parse_check_results
from src.checks.k8s_cluster.__tests__.test_cluster_checks import _healthy_cluster
from src.detectors.k8s_cluster import K8sClusterDetector


class ClusterServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)
        self.service = AgentService(self.workspace)
        self.config = K8sClusterConfig(cluster_name="prod-main")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_check_cluster_output_contract_and_oplog(self) -> None:
        info = _healthy_cluster()
        with patch.object(self.service.cluster_detector, "detect", return_value=info):
            payload = self.service.check_cluster(self.config)

        self.assertEqual(payload["cluster"], "prod-main")
        self.assertEqual(payload["scope"], "k8s-cluster")
        self.assertEqual(payload["target_role"], "k8s-node")
        self.assertEqual(payload["environment_type"], "physical")
        self.assertEqual(payload["node_scope"], "none")
        self.assertEqual(set(payload["control_plane"]), {
            "api_status", "nodes", "control_plane", "etcd", "workloads",
            "events", "certificates", "networking",
        })
        self.assertEqual(len(payload["results"]), 9)
        self.assertEqual(payload["nodes"], [])
        self.assertEqual(payload["node_collection_errors"], {})
        self.assertEqual(payload["summary"]["total_nodes"], 1)
        self.assertEqual(payload["summary"]["checked_nodes"], 0)
        self.assertEqual(payload["collection_errors"], {})

        logs = list((self.workspace / "oplog").glob("modify-check-k8s-*.log"))
        self.assertEqual(len(logs), 1)
        logged = json.loads(logs[0].read_text(encoding="utf-8"))
        self.assertEqual(logged["cluster"], "prod-main")
        self.assertEqual(len(logged["results"]), 9)

    def test_node_scope_none_is_required_in_stage_one(self) -> None:
        config = K8sClusterConfig(cluster_name="prod-main", node_scope="all")
        with self.assertRaises(ConfigurationError):
            self.service.check_cluster(config)

    def test_cluster_results_are_read_only_for_plan_fix(self) -> None:
        info = _healthy_cluster()
        with patch.object(self.service.cluster_detector, "detect", return_value=info):
            payload = self.service.check_cluster(self.config)
        results = parse_check_results(payload)
        self.assertEqual(len(results), 9)
        self.assertEqual(self.service.build_fix_plan(results), [])

    def test_minimal_integration_from_executor_to_plan_fix(self) -> None:
        segments = {
            "api_readyz": "ok",
            "api_livez": "ok",
            "api_version": json.dumps({"gitVersion": "v1.28.2"}),
            "nodes": "{}",
            "leases": json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": "kube-scheduler"},
                            "spec": {"holderIdentity": "master-1"},
                        },
                        {
                            "metadata": {"name": "kube-controller-manager"},
                            "spec": {"holderIdentity": "master-1"},
                        },
                    ]
                }
            ),
            "daemonsets": "{}",
            "pods": "{}",
            "events": "{}",
            "configmaps": "{}",
            "all_daemonsets": "{}",
        }
        raw_output = "\n".join(
            f"__DEVOPS_CLUSTER_GROUP_BEGIN__ {name}\n{body}\n"
            f"__DEVOPS_CLUSTER_GROUP_END__ {name}"
            for name, body in segments.items()
        )
        config = K8sClusterConfig(
            cluster_name="prod-main",
            entry_mode="direct_api",
            api_server="https://127.0.0.1:6443",
        )
        fake_result = CommandResult(
            command="collect",
            return_code=0,
            stdout=raw_output,
            stderr="",
            duration_ms=1,
        )
        with patch(
            "src.executors.local.LocalExecutor.run", return_value=fake_result
        ) as run_mock, patch.object(
            K8sClusterDetector, "build_collection_command", return_value="collect"
        ):
            payload = self.service.check_cluster(config)

        self.assertEqual(payload["entry_mode"], "direct_api")
        self.assertIn("nodes", payload["collection_errors"])
        self.assertIn("certificates", payload["collection_errors"])
        self.assertEqual(len(payload["results"]), 9)
        by_id = {item["check_id"]: item for item in payload["results"]}
        self.assertEqual(by_id["cluster.api_ready"]["status"], "pass")
        self.assertEqual(by_id["cluster.node_ready"]["status"], "error")
        self.assertEqual(by_id["cluster.node_ready"]["suggested_fix"], "unknown")
        self.assertEqual(self.service.build_fix_plan(parse_check_results(payload)), [])
        self.assertGreaterEqual(run_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
