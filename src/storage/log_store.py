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
        # 使用微秒级时间戳，避免批量修复在同秒内连续写日志时相互覆盖审计记录。
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
        path = self.root / f"modify-{object_name}-{timestamp}.log"
        ensure_parent(path)
        with path.open("w", encoding="utf-8") as file:
            json.dump(sanitize_payload(payload), file, ensure_ascii=False, indent=2)
        return path
