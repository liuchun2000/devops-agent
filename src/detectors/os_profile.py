from __future__ import annotations

from typing import Any

_DEBIAN_IDS = {"debian", "ubuntu"}
_RHEL_IDS = {"centos", "rhel", "rocky", "almalinux", "ol", "redhat"}
_PACKAGE_MANAGERS = {
    "debian": "apt-get",
    "rhel7": "yum",
    "rhel9": "dnf",
}


def parse_os_release(text: str) -> dict[str, str]:
    """解析 /etc/os-release 的 KEY=VALUE 行，供 OS 归一化使用。"""
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def normalize_os_profile(os_release: dict[str, str]) -> dict[str, Any]:
    """将 /etc/os-release 事实归一化为 os_family、os_profile 与 package_manager。"""
    os_id = (os_release.get("ID") or "").lower()
    version_id = (os_release.get("VERSION_ID") or "").strip()
    id_like = (os_release.get("ID_LIKE") or "").lower().split()
    major = version_id.split(".")[0] if version_id.split(".")[0].isdigit() else ""

    family = "unknown"
    profile = "unknown"
    if os_id in _DEBIAN_IDS or ("debian" in id_like and os_id not in _RHEL_IDS):
        family = "debian"
        profile = os_id if os_id in _DEBIAN_IDS else "debian"
    elif os_id in _RHEL_IDS or "rhel" in id_like or "fedora" in id_like:
        if major == "7":
            family, profile = "rhel7", f"{os_id or 'rhel'}7"
        elif major == "9":
            family, profile = "rhel9", f"{os_id or 'rhel'}9"

    return {
        "os_family": family,
        "os_profile": profile,
        "package_manager": _PACKAGE_MANAGERS.get(family, "unknown"),
        "supported": family != "unknown",
    }
