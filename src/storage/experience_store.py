from __future__ import annotations

from datetime import datetime
from pathlib import Path

from src.core.exceptions import ConfigurationError
from src.core.utils import mask_sensitive_text


class ExperienceStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def append(
        self,
        object_type: str,
        problem_id: str,
        problem: str,
        deal_method: str,
        related_rule: str,
    ) -> Path:
        path = self.root / f"{object_type}.exp"
        if not path.exists():
            raise ConfigurationError(f"经验文件不存在: {path}")
        line = (
            f"{problem_id}|{mask_sensitive_text(problem)}|"
            f"{mask_sensitive_text(deal_method)}|{related_rule}|"
            f"{datetime.now().isoformat()}\n"
        )
        with path.open("a", encoding="utf-8") as file:
            file.write(line)
        return path
