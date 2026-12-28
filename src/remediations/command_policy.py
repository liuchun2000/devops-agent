from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Sequence

from src.remediations.fixes import REMEDIATIONS
from src.remediations.tool_install import build_install_allowlist_patterns


@dataclass(frozen=True, slots=True)
class CommandRule:
    rule_id: str
    pattern: str
    reason: str
    regex: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "regex", re.compile(self.pattern, re.IGNORECASE))


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    allowed: bool
    rule_id: str | None = None
    reason: str = ""


# 规则按匹配优先级排列：具体的文件覆写先于通用命令词，保证拒绝原因准确。
DEFAULT_DENYLIST: tuple[CommandRule, ...] = (
    CommandRule("deny-recursive-remove", r"\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*\b", "禁止递归删除命令"),
    CommandRule(
        "deny-disk-format",
        r"\b(?:mkfs(?:\.\w+)?|wipefs|fdisk|parted|shred)\b",
        "禁止格式化或改写分区表",
    ),
    CommandRule("deny-raw-disk-write", r"\bdd\s+if=", "禁止裸设备写入"),
    CommandRule(
        "deny-power-control",
        r"\b(?:shutdown|reboot|halt|poweroff|init\s+[06])\b",
        "禁止关机或重启主机",
    ),
    CommandRule(
        "deny-critical-file-overwrite",
        r"(?:>{1,2})\s*(?:/etc/(?:passwd|shadow|fstab|sudoers|ssh/)|/boot/|/proc/sys/)",
        "禁止覆写认证、启动或内核参数文件",
    ),
    CommandRule(
        "deny-user-management",
        r"\b(?:useradd|userdel|usermod|groupadd|groupdel|passwd|visudo)\b",
        "禁止修改账号与权限配置",
    ),
    CommandRule("deny-open-permission", r"\bchmod\s+(?:-R\s+)?0?777\b", "禁止开放全权限"),
    CommandRule(
        "deny-firewall-flush",
        r"\b(?:iptables|ip6tables|nft)\s+-[FXZ]\b",
        "禁止清空或重置防火墙规则",
    ),
    CommandRule(
        "deny-network-down",
        r"\b(?:ip\s+link\s+set|nmcli\s+(?:device\s+disconnect|connection\s+delete))\b",
        "禁止断开网络链路或删除连接",
    ),
    CommandRule(
        "deny-critical-service",
        r"\bsystemctl\s+(?:stop|disable|mask|restart)\s+"
        r"(?:sshd?|kubelet|containerd|docker|crio|network|NetworkManager|"
        r"firewalld|etcd|kube-apiserver)\b",
        "禁止操作关键基础服务",
    ),
    CommandRule(
        "deny-package-removal",
        r"\b(?:apt-get|apt|yum|dnf|rpm)\s+"
        r"(?:remove|purge|erase|autoremove|upgrade|dist-upgrade)\b",
        "禁止卸载或批量升级软件包",
    ),
    CommandRule(
        "deny-force-kill",
        r"\b(?:kill|pkill|killall)\s+-(?:9|KILL|SIGKILL)\b",
        "禁止强制终止进程",
    ),
    CommandRule("deny-kernel-module-remove", r"\b(?:rmmod|modprobe\s+-r)\b", "禁止卸载内核模块"),
    CommandRule(
        "deny-reverse-shell",
        r"\b(?:nc|ncat|netcat)\b[^\n]*\s-e\b|\bbash\s+-i\b",
        "禁止建立交互式反弹 shell",
    ),
    CommandRule(
        "deny-pipe-to-shell",
        r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sh|bash)\b",
        "禁止下载内容直接交给 shell 执行",
    ),
    CommandRule(
        "deny-k8s-destructive",
        r"\b(?:kubectl|oc)\s+delete\b|\bkubeadm\s+reset\b|\betcdctl\s+del\b",
        "禁止删除集群资源或重置节点",
    ),
    CommandRule("deny-mount-change", r"\b(?:mount|umount|swapoff)\b", "禁止变更挂载与交换分区"),
    CommandRule("deny-selinux-disable", r"\bsetenforce\s+0\b", "禁止关闭 SELinux 强制模式"),
)

# 白名单以 remediations/ 中已定义的完整修复命令与受控工具安装命令为唯一集合，与黑名单共同构成双控。
DEFAULT_ALLOWLIST: tuple[str, ...] = tuple(
    re.escape(definition.command) for definition in REMEDIATIONS.values()
) + build_install_allowlist_patterns()

_SHELL_C_WRAPPER = re.compile(r"""\b(?:sh|bash)\s+-c\s+(['"])(.*?)\1""", re.DOTALL)


def _expand_shell_wrappers(command: str) -> list[str]:
    """展开 sh -c/bash -c 的内层命令，避免把危险命令藏在包装层里绕过检查。"""
    segments = [command]
    seen = {command}
    for _ in range(4):
        added: list[str] = []
        for segment in segments:
            for match in _SHELL_C_WRAPPER.finditer(segment):
                inner = match.group(2)
                if inner not in seen:
                    seen.add(inner)
                    added.append(inner)
        if not added:
            break
        segments.extend(added)
    return segments


class CommandPolicy:
    """修复命令执行前的策略校验：黑名单与白名单默认双控，allowlist=() 可仅启用黑名单。"""

    def __init__(
        self,
        denylist: Sequence[CommandRule] | None = None,
        allowlist: Sequence[str] | None = None,
    ) -> None:
        self._denylist = tuple(denylist) if denylist is not None else DEFAULT_DENYLIST
        allowlist_patterns = DEFAULT_ALLOWLIST if allowlist is None else allowlist
        self._allowlist = (
            tuple(re.compile(pattern) for pattern in allowlist_patterns)
            if allowlist_patterns
            else None
        )

    def check(self, command: str) -> PolicyDecision:
        if not command.strip():
            return PolicyDecision(False, "deny-empty-command", "禁止执行空命令")
        for segment in _expand_shell_wrappers(command):
            for rule in self._denylist:
                if rule.regex.search(segment):
                    return PolicyDecision(False, rule.rule_id, rule.reason)
        # 白名单要求整条命令与已定义修复动作完全一致，避免附加命令拼接绕过。
        if self._allowlist is not None and not any(
            regex.fullmatch(command) for regex in self._allowlist
        ):
            return PolicyDecision(
                False, "allowlist-denied", "命令不在允许执行的修复动作范围内"
            )
        return PolicyDecision(True)
