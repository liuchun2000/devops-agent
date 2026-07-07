from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.storage.connection_store import ConnectionStore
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


if __name__ == "__main__":
    unittest.main()
