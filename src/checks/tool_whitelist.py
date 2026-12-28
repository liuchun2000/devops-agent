from __future__ import annotations

from typing import Any, Iterable

from src.core.models import ExecutionContext, SystemInfo

INSTALL_POLICY = "stage3_detect_only"

# 阶段 3 约定：tool_whitelist.<tool>=true 仅表示用户已确认该工具可安装，
# 采集与规则阶段只输出缺失事实与确认状态，不执行任何包安装动作（安装留到阶段 4）。
def build_tool_confirmation(
    context: ExecutionContext,
    system_info: SystemInfo,
    required_tools: Iterable[str],
) -> dict[str, Any]:
    tools = list(dict.fromkeys(required_tools))
    missing = [tool for tool in tools if system_info.tools.get(tool) is not True]
    return {
        "required_tools": tools,
        "missing_tools": missing,
        "tool_whitelist": {
            tool: {
                "confirmed": bool(context.tool_whitelist.get(tool, False)),
                "config_key": f"tool_whitelist.{tool}",
            }
            for tool in missing
        },
        "install_policy": INSTALL_POLICY,
    }


def tool_missing_hint(confirmation: dict[str, Any]) -> str:
    """生成给用户看的确认提示，未确认与已确认但未安装给出不同说明。"""
    hints: list[str] = []
    for tool in confirmation.get("missing_tools", []):
        status = confirmation["tool_whitelist"][tool]
        if status["confirmed"]:
            hints.append(
                f"工具 {tool} 已确认（{status['config_key']}=true），阶段 3 不自动安装，请人工安装后重试"
            )
        else:
            hints.append(
                f"工具 {tool} 缺失，确认后可设置 {status['config_key']}=true 并人工安装"
            )
    return "；".join(hints)
