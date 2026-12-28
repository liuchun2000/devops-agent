from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

MASKED_VALUE = "***"
_SENSITIVE_ASSIGNMENT = re.compile(
    r"\b(TARGET_PASSWORD|JUMP_PASSWORD)=('[^']*'|\"[^\"]*\"|[^\s]+)"
)
_SENSITIVE_CLI_OPTION = re.compile(
    r"(--password\s+)('[^']*'|\"[^\"]*\"|[^\s]+)"
)
_SENSITIVE_KEYWORDS = ("password", "passwd", "token", "apikey", "api_key", "secret")


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def load_json_file(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def mask_sensitive_text(text: str) -> str:
    """脱敏命令与回显文本中的 SSH 密码等敏感值，供日志与结果输出使用。"""
    text = _SENSITIVE_ASSIGNMENT.sub(r"\1=" + MASKED_VALUE, text)
    return _SENSITIVE_CLI_OPTION.sub(r"\1" + MASKED_VALUE, text)


def sanitize_payload(payload: Any) -> Any:
    """递归脱敏落盘或输出结构中的敏感字段与文本，避免明文凭据进入日志和结果。"""
    if isinstance(payload, dict):
        return {
            key: (
                MASKED_VALUE
                if isinstance(key, str)
                and any(word in key.lower() for word in _SENSITIVE_KEYWORDS)
                and value is not None
                else sanitize_payload(value)
            )
            for key, value in payload.items()
        }
    if isinstance(payload, list):
        return [sanitize_payload(item) for item in payload]
    if isinstance(payload, str):
        return mask_sensitive_text(payload)
    return payload


def dump_json_file(path: Path, payload: Any) -> None:
    ensure_parent(path)
    with path.open("w", encoding="utf-8") as file:
        json.dump(sanitize_payload(payload), file, ensure_ascii=False, indent=2)


def normalize_text(value: str) -> str:
    return value.strip()
