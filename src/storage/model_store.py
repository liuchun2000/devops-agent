from __future__ import annotations

from pathlib import Path

from src.core.exceptions import ConfigurationError
from src.core.utils import load_json_file


class ModelConfigStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def load(self, file_name: str = "models.json") -> dict:
        path = self.root / file_name
        if not path.exists():
            raise ConfigurationError(f"模型配置不存在: {path}")
        payload = load_json_file(path)
        if not isinstance(payload, dict):
            raise ConfigurationError("模型配置必须为 JSON 对象")
        return payload
