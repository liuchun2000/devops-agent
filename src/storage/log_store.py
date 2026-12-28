from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from src.core.utils import ensure_parent, sanitize_payload


class OperationLogStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, object_name: str, payload: dict[str, Any]) -> Path:
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        path = self.root / f"modify-{object_name}-{timestamp}.log"
        ensure_parent(path)
        with path.open("w", encoding="utf-8") as file:
            json.dump(sanitize_payload(payload), file, ensure_ascii=False, indent=2)
        return path
