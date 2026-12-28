#!/usr/bin/env bash

hostname_value="$(hostname 2>/dev/null || echo unknown)"
os_type="$(uname -s 2>/dev/null || echo unknown)"
kernel_version="$(uname -r 2>/dev/null || echo unknown)"
collection_errors=""
target_role="${DEVOPS_TARGET_ROLE:-physical}"
sysctl_entries=""
config_entries=""
vm_insights_entries=""

append_error() {
  key="$1"
  message="$2"
  if printf '%s' "$collection_errors" | grep -q "\"${key}\":"; then
    return
  fi
  if [ -n "$collection_errors" ]; then
    collection_errors="${collection_errors},"
  fi
  collection_errors="${collection_errors}\"${key}\":\"${message}\""
}

case "$target_role" in
  physical|vm|k8s-node) ;;
  *)
    append_error "target_role" "unsupported_target_role"
    target_role="physical"
    ;;
esac

escape_json_value() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr '\n\t\r' '   '
}

append_json_entry() {
  current_value="$1"
  key="$2"
  value="$3"
  value="$(escape_json_value "$value")"
  if [ -n "$current_value" ]; then
    current_value="${current_value},"
  fi
  printf '%s"%s":"%s"' "$current_value" "$key" "$value"
}

append_sysctl() {
  key="$1"
  value="$2"
  sysctl_entries="$(append_json_entry "$sysctl_entries" "$key" "$value")"
}

append_config() {
  key="$1"
  value="$2"
  config_entries="$(append_json_entry "$config_entries" "$key" "$value")"
}

append_vm_insight() {
  key="$1"
  value="$2"
  vm_insights_entries="$(append_json_entry "$vm_insights_entries" "$key" "$value")"
}

read_sysctl_value() {
  sysctl -n "$1" 2>/dev/null || echo unknown
}

capture_config_matches() {
  key="$1"
  shift
  grep -h -E "^[[:space:]]*($key)[[:space:]]*=" "$@" 2>/dev/null | tail -n 1
}

capture_limit_matches() {
  pattern="$1"
  shift
  grep -h -E "$pattern" "$@" 2>/dev/null | tail -n 1
}

if [ "$os_type" != "Linux" ]; then
  hostname_value="$(escape_json_value "$hostname_value")"
  cat <<EOF
{
  "hostname": "${hostname_value}",
  "os_type": "${os_type}",
  "os_version": "unsupported",
  "kernel_version": "${kernel_version}",
  "virtualization_type": "unknown",
  "target_role": "${target_role}",
  "cpu_usage_percent": 0,
  "memory_usage_percent": 0,
  "disk_usage_percent": 0,
  "network_default_interface": "",
  "network_rx_bytes": 0,
  "network_tx_bytes": 0,
  "sysctl": {},
  "config_values": {},
  "vm_insights": {},
  "os_profile": {},
  "partitions": [],
  "collection_errors": {}
}
EOF
  exit 0
fi

os_release_id=""
os_release_version_id=""
os_release_id_like=""
os_release_file="${DEVOPS_OS_RELEASE_FILE:-/etc/os-release}"
if [ -f "$os_release_file" ]; then
  # shellcheck disable=SC1091
  . "$os_release_file"
  os_version="${PRETTY_NAME:-unknown}"
  os_release_id="${ID:-}"
  os_release_version_id="${VERSION_ID:-}"
  os_release_id_like="${ID_LIKE:-}"
else
  os_version="unknown"
  append_error "os_version" "missing_/etc/os-release"
fi

virtualization_type="$(systemd-detect-virt 2>/dev/null || true)"
if [ -z "$virtualization_type" ]; then
  virtualization_type="$(awk -F ': ' '/Hypervisor vendor/ {print $2; exit}' /proc/cpuinfo 2>/dev/null)"
fi
if [ -z "$virtualization_type" ] && [ -r /sys/class/dmi/id/product_name ]; then
  dmi_product="$(head -n 1 /sys/class/dmi/id/product_name 2>/dev/null)"
  case "$dmi_product" in
    *VirtualBox*|*VMware*|*KVM*|*QEMU*|*Xen*|*Microsoft*) virtualization_type="$dmi_product" ;;
  esac
fi
if [ -z "$virtualization_type" ] && command -v dmidecode >/dev/null 2>&1; then
  dmi_product="$(dmidecode -s system-product-name 2>/dev/null)"
  case "$dmi_product" in
    *VirtualBox*|*VMware*|*KVM*|*QEMU*|*Xen*|*Microsoft*) virtualization_type="$dmi_product" ;;
  esac
fi
if [ -z "$virtualization_type" ]; then
  virtualization_type="physical"
fi

# top -bn2 -d 1 取第二批采样，避免 -bn1 返回自系统启动以来的平均值。
cpu_idle="$(LC_ALL=C top -bn2 -d 1 2>/dev/null | awk '/Cpu\(s\)|%Cpu/ {idle=$8} END {print idle}')"
if [ -z "$cpu_idle" ]; then
  cpu_idle="0"
  append_error "cpu_usage_percent" "top_or_awk_unavailable"
fi
cpu_usage_percent="$(awk -v idle="$cpu_idle" 'BEGIN {printf "%.2f", 100-idle}' 2>/dev/null || echo 0)"

memory_usage_percent="$(free 2>/dev/null | awk '/Mem:/ {printf "%.2f", $3/$2*100}')"
if [ -z "$memory_usage_percent" ]; then
  memory_usage_percent="0"
  append_error "memory_usage_percent" "free_or_awk_unavailable"
fi

disk_usage_percent="$(df / 2>/dev/null | awk 'NR==2 {gsub(/%/, "", $5); print $5}')"
if [ -z "$disk_usage_percent" ]; then
  disk_usage_percent="0"
  append_error "disk_usage_percent" "df_or_awk_unavailable"
fi

default_interface="$(ip route 2>/dev/null | awk '/default/ {print $5; exit}')"
if [ -n "$default_interface" ]; then
  rx_bytes="$(cat "/sys/class/net/${default_interface}/statistics/rx_bytes" 2>/dev/null || echo 0)"
  tx_bytes="$(cat "/sys/class/net/${default_interface}/statistics/tx_bytes" 2>/dev/null || echo 0)"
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
systemd_nofile="$(grep -h -E '^[[:space:]]*DefaultLimitNOFILE=' /etc/systemd/system.conf 2>/dev/null | tail -n 1)"
systemd_nproc="$(grep -h -E '^[[:space:]]*DefaultLimitNPROC=' /etc/systemd/system.conf 2>/dev/null | tail -n 1)"
append_config "sysctl_files" "$sysctl_sources"
append_config "limits_nofile" "$limits_nofile"
append_config "limits_nproc" "$limits_nproc"
append_config "systemd_default_limit_nofile" "$systemd_nofile"
append_config "systemd_default_limit_nproc" "$systemd_nproc"
append_config "os_release_id" "$os_release_id"
append_config "os_release_version_id" "$os_release_version_id"
append_config "os_release_id_like" "$os_release_id_like"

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
  cpu_model_name="$(awk -F ': ' '/model name/ {print $2; exit}' /proc/cpuinfo 2>/dev/null)"
  hypervisor_vendor="$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null | head -n 1)"
  if [ -z "$hypervisor_vendor" ]; then
    hypervisor_vendor="$(awk -F ': ' '/Hypervisor vendor/ {print $2; exit}' /proc/cpuinfo 2>/dev/null)"
  fi
  numa_nodes="$(lscpu 2>/dev/null | awk -F: '/NUMA node\(s\)/ {gsub(/^[ \t]+/, "", $2); print $2; exit}')"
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

partitions_json=""
if command -v df >/dev/null 2>&1; then
  df_columns="$(df -PT 2>/dev/null || true)"
  if [ -z "$df_columns" ]; then
    df_columns="$(df -P 2>/dev/null || true)"
  fi
  lsblk_rota="$(lsblk -rn -o NAME,ROTA 2>/dev/null || true)"
  while IFS='|' read -r device fstype used_percent mountpoint; do
    if [ -z "$device" ] || [ -z "$mountpoint" ]; then
      continue
    fi
    inode_used="$(df -i -P "$mountpoint" 2>/dev/null | awk 'NR==2 {gsub(/%/, "", $5); print $5}')"
    case "$used_percent" in
      ''|*[!0-9]*) used_percent="0"; append_error "partitions" "df_or_awk_unavailable" ;;
    esac
    case "$inode_used" in
      ''|*[!0-9]*) inode_used="0"; append_error "partitions" "df_inode_unavailable" ;;
    esac
    virtual="false"
    case "$device" in
      tmpfs|devtmpfs|overlay|squashfs) virtual="true" ;;
    esac
    case "$fstype" in
      tmpfs|devtmpfs|overlay|squashfs) virtual="true" ;;
    esac
    base_disk="$(basename "$device" | sed -E 's/p?[0-9]+$//')"
    rota="$(printf '%s\n' "$lsblk_rota" | awk -v name="$base_disk" '$1 == name {print $2; exit}')"
    disk_type="unknown"
    if [ "$rota" = "0" ]; then
      disk_type="ssd"
    elif [ "$rota" = "1" ]; then
      disk_type="hdd"
    fi
    device="$(escape_json_value "$device")"
    fstype="$(escape_json_value "$fstype")"
    mountpoint="$(escape_json_value "$mountpoint")"
    if [ -n "$partitions_json" ]; then
      partitions_json="${partitions_json},"
    fi
    partitions_json="${partitions_json}{\"mountpoint\":\"${mountpoint}\",\"device\":\"${device}\",\"fstype\":\"${fstype}\",\"used_percent\":${used_percent},\"inode_used_percent\":${inode_used},\"disk_type\":\"${disk_type}\",\"virtual\":${virtual}}"
  done <<EOF
$(printf '%s\n' "$df_columns" | awk 'NR>1 {if (NF >= 7) {gsub(/%/, "", $6); printf "%s|%s|%s|%s\n", $1, $2, $6, $7} else if (NF >= 6) {gsub(/%/, "", $5); printf "%s|unknown|%s|%s\n", $1, $5, $6}}')
EOF
else
  append_error "partitions" "df_or_awk_unavailable"
fi

hostname_value="$(escape_json_value "$hostname_value")"
os_version="$(escape_json_value "$os_version")"
kernel_version="$(escape_json_value "$kernel_version")"
virtualization_type="$(escape_json_value "$virtualization_type")"
default_interface="$(escape_json_value "$default_interface")"

cat <<EOF
{
  "hostname": "${hostname_value}",
  "os_type": "${os_type}",
  "os_version": "${os_version}",
  "kernel_version": "${kernel_version}",
  "virtualization_type": "${virtualization_type}",
  "target_role": "${target_role}",
  "cpu_usage_percent": ${cpu_usage_percent:-0},
  "memory_usage_percent": ${memory_usage_percent:-0},
  "disk_usage_percent": ${disk_usage_percent:-0},
  "network_default_interface": "${default_interface}",
  "network_rx_bytes": ${rx_bytes:-0},
  "network_tx_bytes": ${tx_bytes:-0},
  "sysctl": {${sysctl_entries}},
  "config_values": {${config_entries}},
  "vm_insights": {${vm_insights_entries}},
  "os_profile": {},
  "partitions": [${partitions_json}],
  "collection_errors": {${collection_errors}}
}
EOF
