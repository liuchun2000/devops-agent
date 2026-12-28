from __future__ import annotations

import re

# 允许批量安装的工具与软件包映射；GPU 驱动包不在映射内，需按厂商仓库人工安装。
AUTO_INSTALL_TOOLS: dict[str, str] = {
    "ethtool": "ethtool",
    "smartctl": "smartmontools",
    "dmidecode": "dmidecode",
    "ipmitool": "ipmitool",
}

# 需要人工安装、不自动执行的工具，批量模式仅给出跳过原因。
MANUAL_INSTALL_TOOLS: dict[str, str] = {
    "nvidia-smi": "GPU 驱动需按厂商仓库人工安装",
    "rocm-smi": "GPU 驱动需按厂商仓库人工安装",
}

_PACKAGE_MANAGER_TEMPLATES: dict[str, str] = {
    "apt-get": "sudo apt-get install -y {package}",
    "yum": "sudo yum install -y {package}",
    "dnf": "sudo dnf install -y {package}",
}


def build_tool_install_command(tool: str, package_manager: str | None) -> str | None:
    """按 OS 包管理器生成受控的安装命令；工具或包管理器不在白名单内返回 None。"""
    package = AUTO_INSTALL_TOOLS.get(tool)
    if not package or not package_manager:
        return None
    template = _PACKAGE_MANAGER_TEMPLATES.get(package_manager)
    if not template:
        return None
    return template.format(package=package)


def build_install_allowlist_patterns() -> tuple[str, ...]:
    """生成工具安装命令的整条匹配白名单，保证命令策略只放行预定义的包安装动作。"""
    commands = {
        build_tool_install_command(tool, manager)
        for tool in AUTO_INSTALL_TOOLS
        for manager in _PACKAGE_MANAGER_TEMPLATES
    }
    return tuple(re.escape(command) for command in sorted(c for c in commands if c))


def tool_install_skip_reason(
    tool: str, confirmed: bool, package_manager: str | None
) -> str | None:
    """返回不能自动安装的原因；可自动安装时返回 None。"""
    if not confirmed:
        return "not_confirmed"
    if tool in MANUAL_INSTALL_TOOLS:
        return "manual_install_required"
    if tool not in AUTO_INSTALL_TOOLS:
        return "manual_install_required"
    if build_tool_install_command(tool, package_manager) is None:
        return "unsupported_package_manager"
    return None
