from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.core.exceptions import ConfigurationError
from src.core.utils import dump_json_file
from src.storage.connection_store import ConnectionStore
from src.storage.log_store import OperationLogStore
from src.storage.model_store import ModelConfigStore


class StorageTestCase(unittest.TestCase):
    def test_load_model_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "models.json").write_text('{"default": {"url": "x"}}', encoding="utf-8")
            store = ModelConfigStore(root)
            payload = store.load()
            self.assertIn("default", payload)

    def test_load_connection_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "ssh.json").write_text(
                json.dumps(
                    {
                        "mode": "ssh",
                        "host": "10.0.0.2",
                        "user": "root",
                        "password": "rootpass",
                        "jump_host": {"host": "10.0.0.1", "user": "jump", "port": 2222},
                    }
                ),
                encoding="utf-8",
            )
            store = ConnectionStore(root)
            target = store.load_target("ssh.json")
            self.assertEqual(target.host, "10.0.0.2")
            self.assertEqual(target.jump_host.host, "10.0.0.1")
            self.assertEqual(target.password, "rootpass")

    def test_log_store_and_dump_json_sanitize_sensitive_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            payload = {
                "password": "rootpass",
                "command_result": {
                    "command": "TARGET_PASSWORD='root pass' JUMP_PASSWORD=jumppass expect ssh_expect.exp",
                    "stdout": "ok",
                },
            }
            log_path = OperationLogStore(root / "oplog").write("fix", payload)
            output_path = root / "results" / "fix-result.json"
            dump_json_file(output_path, payload)
            for path in (log_path, output_path):
                with self.subTest(path=path.name):
                    text = path.read_text(encoding="utf-8")
                    self.assertNotIn("rootpass", text)
                    self.assertNotIn("root pass", text)
                    self.assertNotIn("jumppass", text)
                    self.assertIn("***", text)

    def test_load_cluster_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "cluster.json").write_text(
                json.dumps(
                    {
                        "cluster_name": "prod-main",
                        "entry_mode": "master_ssh",
                        "kubeconfig": "/etc/kubernetes/admin.conf",
                        "master": {
                            "mode": "ssh",
                            "host": "10.0.0.2",
                            "user": "ops",
                            "role": "k8s-node",
                        },
                        "node_scope": "explicit",
                        "explicit_nodes": ["node-1"],
                        "node_ssh_template": {
                            "user": "ops",
                            "port": 2222,
                            "password_ref": "env:NODE_PASSWORD",
                        },
                        "node_credential_exceptions": {"node-2": "node-2.json"},
                    }
                ),
                encoding="utf-8",
            )
            config = ConnectionStore(root).load_cluster_config("cluster.json")
            self.assertEqual(config.cluster_name, "prod-main")
            self.assertEqual(config.node_scope, "explicit")
            self.assertEqual(config.explicit_nodes, ["node-1"])
            self.assertEqual(config.node_ssh_template["user"], "ops")
            self.assertEqual(config.node_credential_exceptions, {"node-2": "node-2.json"})
            self.assertEqual(config.api_timeout, 15)
            self.assertIsNotNone(config.master)
            self.assertEqual(config.master.host, "10.0.0.2")

            (root / "invalid.json").write_text(
                json.dumps({"entry_mode": "direct_api"}), encoding="utf-8"
            )
            with self.assertRaises(ConfigurationError):
                ConnectionStore(root).load_cluster_config("invalid.json")


if __name__ == "__main__":
    unittest.main()
