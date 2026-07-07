#!/usr/bin/env bash
set -euo pipefail

hostname_value="$(hostname)"
os_type="$(uname -s)"
kernel_version="$(uname -r)"

if [[ "${os_type}" != "Linux" ]]; then
  echo "{\"hostname\": \"${hostname_value}\", \"os_type\": \"${os_type}\", \"os_version\": \"unsupported\", \"kernel_version\": \"${kernel_version}\", \"virtualization_type\": \"unknown\", \"cpu_usage_percent\": 0, \"memory_usage_percent\": 0, \"disk_usage_percent\": 0, \"network_default_interface\": \"\", \"network_rx_bytes\": 0, \"network_tx_bytes\": 0, \"sysctl\": {}}"
  exit 0
fi

if [[ -f /etc/os-release ]]; then
  # shellcheck disable=SC1091
  source /etc/os-release
  os_version="${PRETTY_NAME:-unknown}"
else
  os_version="unknown"
fi

virtualization_type="$(systemd-detect-virt 2>/dev/null || true)"
if [[ -z "${virtualization_type}" ]]; then
  virtualization_type="physical"
fi

cpu_idle="$(top -bn1 | awk '/Cpu\(s\)/ {print $8; exit}')"
cpu_usage_percent="$(awk -v idle="${cpu_idle:-0}" 'BEGIN {printf "%.2f", 100-idle}')"

memory_usage_percent="$(free | awk '/Mem:/ {printf "%.2f", $3/$2*100}')"
disk_usage_percent="$(df / | awk 'NR==2 {gsub("%", "", $5); print $5}')"

default_interface="$(ip route | awk '/default/ {print $5; exit}')"
if [[ -n "${default_interface}" ]]; then
  rx_bytes="$(cat "/sys/class/net/${default_interface}/statistics/rx_bytes" 2>/dev/null || echo 0)"
  tx_bytes="$(cat "/sys/class/net/${default_interface}/statistics/tx_bytes" 2>/dev/null || echo 0)"
else
  rx_bytes="0"
  tx_bytes="0"
fi

tcp_syncookies="$(sysctl -n net.ipv4.tcp_syncookies 2>/dev/null || echo unknown)"
ip_forward="$(sysctl -n net.ipv4.ip_forward 2>/dev/null || echo unknown)"

cat <<EOF
{
  "hostname": "${hostname_value}",
  "os_type": "${os_type}",
  "os_version": "${os_version}",
  "kernel_version": "${kernel_version}",
  "virtualization_type": "${virtualization_type}",
  "cpu_usage_percent": ${cpu_usage_percent:-0},
  "memory_usage_percent": ${memory_usage_percent:-0},
  "disk_usage_percent": ${disk_usage_percent:-0},
  "network_default_interface": "${default_interface}",
  "network_rx_bytes": ${rx_bytes:-0},
  "network_tx_bytes": ${tx_bytes:-0},
  "sysctl": {
    "net.ipv4.tcp_syncookies": "${tcp_syncookies}",
    "net.ipv4.ip_forward": "${ip_forward}"
  }
}
EOF
