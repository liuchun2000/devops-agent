from __future__ import annotations

import json
from pathlib import Path

from src.core.exceptions import ExecutionError, UnsupportedOSError
from src.core.models import ExecutionContext, ExecutionMode, SystemInfo, TargetRole
from src.executors.base import BaseExecutor


class SystemDetector:
    def __init__(self, script_path: Path) -> None:
        self.script_path = script_path

    def detect(self, context: ExecutionContext, executor: BaseExecutor) -> SystemInfo:
        command = self._build_collection_command(context)
        result = executor.run(command, timeout=30)
        if result.return_code != 0:
            stderr = result.stderr.strip()
            stdout = result.stdout.strip()
            raise ExecutionError(
                f"系统信息采集失败: return_code={result.return_code}, stderr={stderr}, stdout={stdout}"
            )

        try:
            payload = self._extract_json_payload(result.stdout)
        except json.JSONDecodeError as exc:
            raise ExecutionError(
                f"系统信息输出不是合法 JSON: stdout={result.stdout.strip()}"
            ) from exc

        os_type = payload.get("os_type", "")
        if os_type.lower() != "linux":
            raise UnsupportedOSError(f"暂不支持的操作系统: {os_type}")

        return SystemInfo(
            hostname=payload["hostname"],
            os_type=os_type,
            os_version=payload["os_version"],
            kernel_version=payload["kernel_version"],
            virtualization_type=payload["virtualization_type"],
            target_role=payload.get("target_role", context.target.role.value),
            cpu_usage_percent=float(payload["cpu_usage_percent"]),
            memory_usage_percent=float(payload["memory_usage_percent"]),
            disk_usage_percent=float(payload["disk_usage_percent"]),
            network_default_interface=payload["network_default_interface"],
            network_rx_bytes=int(payload["network_rx_bytes"]),
            network_tx_bytes=int(payload["network_tx_bytes"]),
            sysctl=payload.get("sysctl", {}),
            config_values=payload.get("config_values", {}),
            vm_insights=payload.get("vm_insights", {}),
            collection_errors=payload.get("collection_errors", {}),
        )

    def _build_collection_command(self, context: ExecutionContext) -> str:
        if context.target.mode == ExecutionMode.LOCAL:
            return f"bash {self.script_path}"
        return build_remote_collection_command(context.target.role)

    def _extract_json_payload(self, raw_output: str) -> dict[str, object]:
        """从可能混有 SSH 交互提示的输出中提取 JSON 结果。"""
        text = raw_output.strip()
        if not text:
            raise json.JSONDecodeError("empty output", raw_output, 0)

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start == -1 or end == -1 or end < start:
                raise
            return json.loads(text[start : end + 1])


def build_remote_collection_command(target_role: TargetRole = TargetRole.PHYSICAL) -> str:
    role_value = target_role.value
    return rf'''DEVOPS_TARGET_ROLE="{role_value}" bash <<"__DEVOPS_AGENT_REMOTE__"
hostname_value="$(hostname 2>/dev/null || echo unknown)"
os_type="$(uname -s 2>/dev/null || echo unknown)"
kernel_version="$(uname -r 2>/dev/null || echo unknown)"
collection_errors=""
target_role="${{DEVOPS_TARGET_ROLE:-physical}}"
sysctl_entries=""
config_entries=""
vm_insights_entries=""

append_json_entry() {{
  current_value="$1"
  key="$2"
  value="$3"
  if [ -n "$current_value" ]; then
    current_value="${{current_value}},"
  fi
  printf '%s"%s":"%s"' "$current_value" "$key" "$value"
}}

append_error() {{
  key="$1"
  message="$2"
  if [ -n "$collection_errors" ]; then
    collection_errors="${{collection_errors}},"
  fi
  collection_errors="${{collection_errors}}\"${{key}}\":\"${{message}}\""
}}

append_sysctl() {{
  key="$1"
  value="$2"
  sysctl_entries="$(append_json_entry "$sysctl_entries" "$key" "$value")"
}}

append_config() {{
  key="$1"
  value="$2"
  config_entries="$(append_json_entry "$config_entries" "$key" "$value")"
}}

append_vm_insight() {{
  key="$1"
  value="$2"
  vm_insights_entries="$(append_json_entry "$vm_insights_entries" "$key" "$value")"
}}

read_sysctl_value() {{
  sysctl -n "$1" 2>/dev/null || echo unknown
}}

capture_config_matches() {{
  key="$1"
  shift
  grep -h -E "^[[:space:]]*(${{key}})[[:space:]]*=" "$@" 2>/dev/null | tail -n 1 | sed 's/"/\\"/g'
}}

capture_limit_matches() {{
  pattern="$1"
  shift
  grep -h -E "$pattern" "$@" 2>/dev/null | tail -n 1 | sed 's/"/\\"/g'
}}

if [ "$os_type" != "Linux" ]; then
  cat <<EOF
{{
  "hostname": "${{hostname_value}}",
  "os_type": "${{os_type}}",
  "os_version": "unsupported",
  "kernel_version": "${{kernel_version}}",
  "virtualization_type": "unknown",
  "target_role": "${{target_role}}",
  "cpu_usage_percent": 0,
  "memory_usage_percent": 0,
  "disk_usage_percent": 0,
  "network_default_interface": "",
  "network_rx_bytes": 0,
  "network_tx_bytes": 0,
  "sysctl": {{}},
  "config_values": {{}},
  "vm_insights": {{}},
  "collection_errors": {{}}
}}
EOF
  exit 0
fi

if [ -f /etc/os-release ]; then
  . /etc/os-release
  os_version="${{PRETTY_NAME:-unknown}}"
else
  os_version="unknown"
  append_error "os_version" "missing_/etc/os-release"
fi

virtualization_type="$(systemd-detect-virt 2>/dev/null || true)"
if [ -z "$virtualization_type" ]; then
  virtualization_type="physical"
fi

cpu_idle="$(LC_ALL=C top -bn1 2>/dev/null | awk '/Cpu\(s\)|%Cpu/ {{print $8; exit}}')"
if [ -z "$cpu_idle" ]; then
  cpu_idle="0"
  append_error "cpu_usage_percent" "top_or_awk_unavailable"
fi
cpu_usage_percent="$(awk -v idle="$cpu_idle" 'BEGIN {{printf "%.2f", 100-idle}}' 2>/dev/null || echo 0)"

memory_usage_percent="$(free 2>/dev/null | awk '/Mem:/ {{printf "%.2f", $3/$2*100}}')"
if [ -z "$memory_usage_percent" ]; then
  memory_usage_percent="0"
  append_error "memory_usage_percent" "free_or_awk_unavailable"
fi

disk_usage_percent="$(df / 2>/dev/null | awk 'NR==2 {{gsub(/%/, "", $5); print $5}}')"
if [ -z "$disk_usage_percent" ]; then
  disk_usage_percent="0"
  append_error "disk_usage_percent" "df_or_awk_unavailable"
fi

default_interface="$(ip route 2>/dev/null | awk '/default/ {{print $5; exit}}')"
if [ -n "$default_interface" ]; then
  rx_bytes="$(cat "/sys/class/net/${{default_interface}}/statistics/rx_bytes" 2>/dev/null || echo 0)"
  tx_bytes="$(cat "/sys/class/net/${{default_interface}}/statistics/tx_bytes" 2>/dev/null || echo 0)"
else
  default_interface=""
  rx_bytes="0"
  tx_bytes="0"
  append_error "network_default_interface" "ip_route_unavailable"
fi

ulimit_nofile="$(ulimit -n 2>/dev/null || echo unknown)"
ulimit_nproc="$(ulimit -u 2>/dev/null || echo unknown)"
append_config "runtime.ulimit_nofile" "$ulimit_nofile"
append_config "runtime.ulimit_nproc" "$ulimit_nproc"

for key in \
  net.ipv4.tcp_syncookies \
  net.ipv4.ip_forward \
  fs.file-max \
  fs.nr_open \
  net.core.somaxconn \
  net.ipv4.tcp_max_syn_backlog \
  net.core.netdev_max_backlog \
  net.ipv4.ip_local_port_range \
  vm.swappiness \
  vm.max_map_count \
  kernel.pid_max \
  fs.inotify.max_user_instances \
  fs.inotify.max_user_watches
do
  value="$(read_sysctl_value "$key")"
  if [ "$value" = "unknown" ]; then
    append_error "$key" "sysctl_unavailable"
  fi
  if [ "$key" = "net.ipv4.ip_local_port_range" ]; then
    value="$(printf '%s' "$value" | tr '\t' ' ')"
  fi
  append_sysctl "$key" "$value"
done

sysctl_sources="$(capture_config_matches 'fs\.file-max|fs\.nr_open|net\.core\.somaxconn|net\.ipv4\.tcp_max_syn_backlog|net\.core\.netdev_max_backlog|net\.ipv4\.ip_local_port_range|net\.ipv4\.tcp_syncookies|net\.ipv4\.ip_forward|vm\.swappiness|vm\.max_map_count|kernel\.pid_max|fs\.inotify\.max_user_instances|fs\.inotify\.max_user_watches|net\.netfilter\.nf_conntrack_tcp_be_liberal|net\.netfilter\.nf_conntrack_max|net\.bridge\.bridge-nf-call-iptables|net\.bridge\.bridge-nf-call-ip6tables' /etc/sysctl.conf /etc/sysctl.d/*.conf)"
limits_nofile="$(capture_limit_matches 'nofile' /etc/security/limits.conf /etc/security/limits.d/*.conf)"
limits_nproc="$(capture_limit_matches 'nproc' /etc/security/limits.conf /etc/security/limits.d/*.conf)"
systemd_nofile="$(grep -h -E '^[[:space:]]*DefaultLimitNOFILE=' /etc/systemd/system.conf 2>/dev/null | tail -n 1 | sed 's/"/\\"/g')"
systemd_nproc="$(grep -h -E '^[[:space:]]*DefaultLimitNPROC=' /etc/systemd/system.conf 2>/dev/null | tail -n 1 | sed 's/"/\\"/g')"
append_config "sysctl_files" "$sysctl_sources"
append_config "limits_nofile" "$limits_nofile"
append_config "limits_nproc" "$limits_nproc"
append_config "systemd_default_limit_nofile" "$systemd_nofile"
append_config "systemd_default_limit_nproc" "$systemd_nproc"

if [ "$target_role" = "k8s-node" ]; then
  for key in \
    net.netfilter.nf_conntrack_tcp_be_liberal \
    net.netfilter.nf_conntrack_max \
    net.bridge.bridge-nf-call-iptables \
    net.bridge.bridge-nf-call-ip6tables
  do
    value="$(read_sysctl_value "$key")"
    if [ "$value" = "unknown" ]; then
      append_error "$key" "sysctl_unavailable"
    fi
    append_sysctl "$key" "$value"
  done
fi

if [ "$virtualization_type" != "physical" ] && [ "$virtualization_type" != "none" ]; then
  cpu_model_name="$(awk -F ': ' '/model name/ {{print $2; exit}}' /proc/cpuinfo 2>/dev/null | sed 's/"/\\"/g')"
  hypervisor_vendor="$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null | head -n 1 | sed 's/"/\\"/g')"
  if [ -z "$hypervisor_vendor" ]; then
    hypervisor_vendor="$(awk -F ': ' '/Hypervisor vendor/ {{print $2; exit}}' /proc/cpuinfo 2>/dev/null | sed 's/"/\\"/g')"
  fi
  numa_nodes="$(lscpu 2>/dev/null | awk -F: '/NUMA node\(s\)/ {{gsub(/^[ \t]+/, "", $2); print $2; exit}}')"
  if [ -z "$numa_nodes" ]; then
    numa_nodes="$(find /sys/devices/system/node -maxdepth 1 -type d -name 'node[0-9]*' 2>/dev/null | wc -l | tr -d ' ')"
  fi
  if [ -z "$numa_nodes" ]; then
    numa_nodes="0"
  fi
  numa_enabled="false"
  if [ "$numa_nodes" -gt 1 ] 2>/dev/null; then
    numa_enabled="true"
  fi
  append_vm_insight "cpu_model_name" "$cpu_model_name"
  append_vm_insight "hypervisor_vendor" "$hypervisor_vendor"
  append_vm_insight "numa_enabled" "$numa_enabled"
  append_vm_insight "numa_nodes" "$numa_nodes"
fi

cat <<EOF
{{
  "hostname": "${{hostname_value}}",
  "os_type": "${{os_type}}",
  "os_version": "${{os_version}}",
  "kernel_version": "${{kernel_version}}",
  "virtualization_type": "${{virtualization_type}}",
  "target_role": "${{target_role}}",
  "cpu_usage_percent": ${{cpu_usage_percent}},
  "memory_usage_percent": ${{memory_usage_percent}},
  "disk_usage_percent": ${{disk_usage_percent}},
  "network_default_interface": "${{default_interface}}",
  "network_rx_bytes": ${{rx_bytes}},
  "network_tx_bytes": ${{tx_bytes}},
  "sysctl": {{${{sysctl_entries}}}},
  "config_values": {{${{config_entries}}}},
  "vm_insights": {{${{vm_insights_entries}}}},
  "collection_errors": {{${{collection_errors}}}}
}}
EOF
__DEVOPS_AGENT_REMOTE__'''


def classify_environment(system_info: SystemInfo) -> str:
    virtualization = system_info.virtualization_type.lower()
    if virtualization in {"kvm", "vmware", "virtualbox", "qemu", "hyper-v"}:
        return "vm"
    return "physical"
