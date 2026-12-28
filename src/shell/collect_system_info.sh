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

trim_field() {
  printf '%s' "$1" | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//'
}

json_number_or_null() {
  case "$1" in
    ''|*[!0-9.-]*) printf 'null' ;;
    *) printf '%s' "$1" ;;
  esac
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
  "node_plugins": {},
  "gpu": {},
  "network_link": {},
  "network_bandwidth": {},
  "hardware": {},
  "tools": {},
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
net_stats_root="${DEVOPS_NET_STATS_ROOT:-/sys/class/net}"
if [ -n "$default_interface" ]; then
  rx_bytes="$(cat "${net_stats_root}/${default_interface}/statistics/rx_bytes" 2>/dev/null || echo 0)"
  tx_bytes="$(cat "${net_stats_root}/${default_interface}/statistics/tx_bytes" 2>/dev/null || echo 0)"
else
  default_interface=""
  rx_bytes="0"
  tx_bytes="0"
  append_error "network_default_interface" "ip_route_unavailable"
fi

# 可选工具只记录存在性，供规则层输出 tool_whitelist 确认提示；本脚本不执行任何安装动作。
tools_entries=""
for tool in nvidia-smi rocm-smi ethtool smartctl ipmitool dmidecode lspci; do
  if command -v "$tool" >/dev/null 2>&1; then
    tools_entries="${tools_entries:+${tools_entries},}\"${tool}\":true"
  else
    tools_entries="${tools_entries:+${tools_entries},}\"${tool}\":false"
  fi
done

network_link_json="{\"interface\":\"\",\"available\":false}"
network_link_speed=""
if [ -n "$default_interface" ]; then
  iface_escaped="$(escape_json_value "$default_interface")"
  if command -v ethtool >/dev/null 2>&1; then
    ethtool_out="$(ethtool "$default_interface" 2>/dev/null || true)"
    if [ -n "$ethtool_out" ]; then
      speed_raw="$(printf '%s\n' "$ethtool_out" | awk -F: '/Speed:/ {gsub(/^[ \t]+/, "", $2); print $2; exit}')"
      speed_mbps="$(printf '%s' "$speed_raw" | sed -E 's/^[^0-9]*([0-9]+).*/\1/')"
      case "$speed_mbps" in ''|*[!0-9]*) speed_mbps="" ;; esac
      duplex_raw="$(printf '%s\n' "$ethtool_out" | awk -F: '/Duplex:/ {gsub(/^[ \t]+/, "", $2); print tolower($2); exit}')"
      link_raw="$(printf '%s\n' "$ethtool_out" | awk -F: '/Link detected:/ {gsub(/^[ \t]+/, "", $2); print tolower($2); exit}')"
      supported_max="$(printf '%s\n' "$ethtool_out" | awk '
        /Supported link modes:/ {capture=1}
        capture {
          if ($0 !~ /Supported link modes:/ && $0 ~ /^[[:space:]]*[A-Za-z].*:/) {capture=0; next}
          line=$0
          while (match(line, /[0-9]+base/)) {
            n=substr(line, RSTART, RLENGTH-4)+0
            if (n>max) max=n
            line=substr(line, RSTART+RLENGTH)
          }
        }
        END {if (max>0) print max}')"
      case "$supported_max" in ''|*[!0-9]*) supported_max="" ;; esac
      speed_json="null"; if [ -n "$speed_mbps" ]; then speed_json="$speed_mbps"; network_link_speed="$speed_mbps"; fi
      supported_json="null"; if [ -n "$supported_max" ]; then supported_json="$supported_max"; fi
      link_json="null"
      case "$link_raw" in
        yes) link_json="true" ;;
        no) link_json="false" ;;
      esac
      duplex_json="$duplex_raw"; [ -n "$duplex_json" ] || duplex_json="unknown"
      duplex_json="$(escape_json_value "$duplex_json")"
      network_link_json="{\"interface\":\"${iface_escaped}\",\"available\":true,\"speed_mbps\":${speed_json},\"duplex\":\"${duplex_json}\",\"link\":${link_json},\"supported_max_mbps\":${supported_json}}"
    else
      append_error "network_link" "ethtool_unsupported"
    fi
  else
    append_error "network_link" "missing_tool:ethtool"
  fi
fi

bandwidth_interval="${DEVOPS_BANDWIDTH_SAMPLE_INTERVAL:-1}"
case "$bandwidth_interval" in ''|*[!0-9.]*) bandwidth_interval="1" ;; esac
network_bandwidth_json="{\"interface\":\"\",\"available\":false}"
if [ -n "$default_interface" ]; then
  iface_escaped="$(escape_json_value "$default_interface")"
  sleep "$bandwidth_interval" 2>/dev/null || true
  rx_bytes_after="$(cat "${net_stats_root}/${default_interface}/statistics/rx_bytes" 2>/dev/null || true)"
  tx_bytes_after="$(cat "${net_stats_root}/${default_interface}/statistics/tx_bytes" 2>/dev/null || true)"
  bandwidth_samples_valid="true"
  for sample_value in "$rx_bytes" "$tx_bytes" "$rx_bytes_after" "$tx_bytes_after"; do
    case "$sample_value" in
      ''|*[!0-9]*) bandwidth_samples_valid="false" ;;
    esac
  done
  case "$bandwidth_samples_valid" in
    false)
      append_error "network_bandwidth" "sampling_unavailable"
      ;;
    true)
      bandwidth_calc="$(awk -v rx1="$rx_bytes" -v rx2="$rx_bytes_after" -v tx1="$tx_bytes" -v tx2="$tx_bytes_after" -v interval="$bandwidth_interval" -v speed="$network_link_speed" 'BEGIN {
        if (interval <= 0) interval = 1
        if (rx2 < rx1 || tx2 < tx1) {print "counter_reset"; exit}
        rx=((rx2-rx1)*8)/(interval*1000000)
        tx=((tx2-tx1)*8)/(interval*1000000)
        util="null"
        if (speed != "" && speed+0 > 0) {
          peak = rx > tx ? rx : tx
          util = sprintf("%.2f", peak / (speed+0) * 100)
        }
        printf "%.4f %.4f %s\n", rx, tx, util
      }')"
      if [ "$bandwidth_calc" = "counter_reset" ]; then
        append_error "network_bandwidth" "counter_reset"
      else
        read -r rx_rate_mbps tx_rate_mbps util_percent <<EOF
${bandwidth_calc}
EOF
        link_speed_json="null"
        if [ -n "$network_link_speed" ]; then link_speed_json="$network_link_speed"; fi
        if [ "$util_percent" = "null" ]; then
          append_error "network_bandwidth" "link_speed_unavailable"
          util_json="null"
        else
          case "$util_percent" in ''|*[!0-9.]*) util_json="null"; append_error "network_bandwidth" "invalid_utilization" ;; *) util_json="$util_percent" ;; esac
        fi
        network_bandwidth_json="{\"interface\":\"${iface_escaped}\",\"available\":true,\"interval_seconds\":${bandwidth_interval},\"rx_rate_mbps\":${rx_rate_mbps:-0},\"tx_rate_mbps\":${tx_rate_mbps:-0},\"link_speed_mbps\":${link_speed_json},\"utilization_percent\":${util_json}}"
      fi
      ;;
  esac
fi

gpu_json="{\"present\":false,\"vendor\":null,\"devices\":[],\"driver_version\":null}"
gpu_detected_vendor=""
if command -v nvidia-smi >/dev/null 2>&1; then
  gpu_csv="$(nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,ecc.errors.uncorrected.aggregate.total,driver_version --format=csv,noheader,nounits 2>/dev/null || true)"
  if [ -n "$gpu_csv" ]; then
    gpu_devices=""
    gpu_driver=""
    while IFS=',' read -r gpu_index gpu_name gpu_util gpu_mem_used gpu_mem_total gpu_temp gpu_ecc gpu_driver_raw; do
      gpu_index="$(trim_field "$gpu_index")"
      [ -n "$gpu_index" ] || continue
      case "$gpu_index" in *[!0-9]*) continue ;; esac
      gpu_name="$(escape_json_value "$(trim_field "$gpu_name")")"
      gpu_util="$(trim_field "$gpu_util")"; case "$gpu_util" in ''|*[!0-9.]*) gpu_util="" ;; esac
      gpu_mem_used="$(trim_field "$gpu_mem_used")"; case "$gpu_mem_used" in ''|*[!0-9.]*) gpu_mem_used="" ;; esac
      gpu_mem_total="$(trim_field "$gpu_mem_total")"; case "$gpu_mem_total" in ''|*[!0-9.]*) gpu_mem_total="" ;; esac
      gpu_temp="$(trim_field "$gpu_temp")"; case "$gpu_temp" in ''|*[!0-9.-]*) gpu_temp="" ;; esac
      gpu_ecc="$(trim_field "$gpu_ecc")"; case "$gpu_ecc" in ''|*[!0-9]*) gpu_ecc="" ;; esac
      gpu_driver="$(escape_json_value "$(trim_field "$gpu_driver_raw")")"
      gpu_mem_percent=""
      if [ -n "$gpu_mem_used" ] && [ -n "$gpu_mem_total" ] && [ "$gpu_mem_total" != "0" ]; then
        gpu_mem_percent="$(awk -v used="$gpu_mem_used" -v total="$gpu_mem_total" 'BEGIN {printf "%.2f", used/total*100}')"
      fi
      gpu_entry="{\"index\":${gpu_index},\"name\":\"${gpu_name}\",\"utilization_percent\":$(json_number_or_null "$gpu_util"),\"memory_used_mb\":$(json_number_or_null "$gpu_mem_used"),\"memory_total_mb\":$(json_number_or_null "$gpu_mem_total"),\"memory_usage_percent\":$(json_number_or_null "$gpu_mem_percent"),\"temperature_celsius\":$(json_number_or_null "$gpu_temp"),\"ecc_uncorrected\":$(json_number_or_null "$gpu_ecc")}"
      gpu_devices="${gpu_devices:+${gpu_devices},}${gpu_entry}"
    done <<EOF
$gpu_csv
EOF
    if [ -n "$gpu_devices" ]; then
      gpu_json="{\"present\":true,\"vendor\":\"nvidia\",\"devices\":[${gpu_devices}],\"driver_version\":\"${gpu_driver:-unknown}\"}"
      gpu_detected_vendor="nvidia"
    fi
  fi
fi
if [ -z "$gpu_detected_vendor" ]; then
  nvidia_present="false"
  if [ -e /dev/nvidia0 ]; then nvidia_present="true"; fi
  if [ "$nvidia_present" = "false" ] && command -v lspci >/dev/null 2>&1; then
    if lspci 2>/dev/null | grep -qi 'nvidia'; then nvidia_present="true"; fi
  fi
  if [ "$nvidia_present" = "true" ]; then
    if command -v nvidia-smi >/dev/null 2>&1; then
      append_error "gpu" "nvidia_smi_failed"
    else
      append_error "gpu" "missing_tool:nvidia-smi"
    fi
    gpu_json="{\"present\":true,\"vendor\":\"nvidia\",\"devices\":[],\"driver_version\":null}"
    gpu_detected_vendor="nvidia"
  fi
fi
if [ -z "$gpu_detected_vendor" ]; then
  amd_present="false"
  if [ -e /dev/kfd ]; then amd_present="true"; fi
  if [ "$amd_present" = "false" ] && command -v lspci >/dev/null 2>&1; then
    if lspci 2>/dev/null | grep -qiE 'amd/ati|advanced micro devices'; then amd_present="true"; fi
  fi
  if [ "$amd_present" = "true" ]; then
    if command -v rocm-smi >/dev/null 2>&1; then
      append_error "gpu" "amd_metrics_not_supported"
    else
      append_error "gpu" "missing_tool:rocm-smi"
    fi
    gpu_json="{\"present\":true,\"vendor\":\"amd\",\"devices\":[],\"driver_version\":null}"
  fi
fi

# 硬件巡检只针对物理事实采集；VM 采集结果为空，规则层也不会在 VM 场景装配硬件规则。
hardware_inventory_json="{\"available\":false}"
hardware_smart_json="{\"available\":false,\"disks\":[]}"
hardware_ecc_json="{\"available\":false}"
hardware_mce_json="{\"available\":false}"
hardware_ipmi_json="{\"available\":false,\"abnormal_sensors\":[]}"
is_physical_host="false"
case "$virtualization_type" in physical|none|"") is_physical_host="true" ;; esac
if [ "$is_physical_host" = "true" ]; then
  if command -v dmidecode >/dev/null 2>&1; then
    dmi_manufacturer="$(dmidecode -s system-manufacturer 2>/dev/null || true)"
    dmi_product="$(dmidecode -s system-product-name 2>/dev/null || true)"
    dmi_bios="$(dmidecode -s bios-version 2>/dev/null || true)"
    if [ -z "$dmi_manufacturer$dmi_product$dmi_bios" ]; then
      append_error "hardware.inventory" "dmidecode_permission_denied"
    else
      dmi_memory_modules="$(dmidecode -t memory 2>/dev/null | grep -cE '^[[:space:]]*Size: [0-9]+' || true)"
      dmi_cpu_sockets="$(dmidecode -t processor 2>/dev/null | grep -ci 'Socket Designation' || true)"
      hardware_inventory_json="{\"available\":true,\"manufacturer\":\"$(escape_json_value "$(trim_field "$dmi_manufacturer")")\",\"product_name\":\"$(escape_json_value "$(trim_field "$dmi_product")")\",\"bios_version\":\"$(escape_json_value "$(trim_field "$dmi_bios")")\",\"memory_modules\":${dmi_memory_modules:-0},\"cpu_sockets\":${dmi_cpu_sockets:-0}}"
    fi
  else
    append_error "hardware.inventory" "missing_tool:dmidecode"
  fi

  if ! command -v smartctl >/dev/null 2>&1; then
    append_error "hardware.storage_smart" "missing_tool:smartctl"
  else
    smart_disks="$(lsblk -dn -o NAME,TYPE 2>/dev/null | awk '$2 == "disk" && $1 !~ /^(loop|ram|sr|zram|dm-)/ {print $1}')"
    if [ -z "$smart_disks" ]; then
      append_error "hardware.storage_smart" "no_disks_detected"
    else
      smart_entries=""
      smart_usable="false"
      while read -r disk_name; do
        [ -n "$disk_name" ] || continue
        smart_out="$(smartctl -a "/dev/${disk_name}" 2>/dev/null || true)"
        health="unknown"
        if printf '%s\n' "$smart_out" | grep -qE 'SMART overall-health|SMART Health Status|Model Number|Product:' 2>/dev/null; then
          smart_usable="true"
        fi
        case "$smart_out" in
          *"SMART overall-health self-assessment test result: FAILED"*) health="failed" ;;
          *"SMART overall-health self-assessment test result: PASSED"*) health="passed" ;;
          *"SMART Health Status: OK"*) health="passed" ;;
          *"SMART Health Status:"*) health="failed" ;;
        esac
        reallocated="$(printf '%s\n' "$smart_out" | awk '$2 == "Reallocated_Sector_Ct" {print $NF; exit}')"
        case "$reallocated" in ''|*[!0-9]*) reallocated="" ;; esac
        media_errors="$(printf '%s\n' "$smart_out" | awk -F: '/Media and Data Integrity Errors/ {gsub(/[^0-9]/, "", $2); print $2; exit}')"
        case "$media_errors" in ''|*[!0-9]*) media_errors="" ;; esac
        temp_value="$(printf '%s\n' "$smart_out" | awk '$2 == "Temperature_Celsius" {print $NF; exit}')"
        if [ -z "$temp_value" ]; then
          temp_value="$(printf '%s\n' "$smart_out" | awk -F: '/^Temperature:/ {gsub(/[^0-9]/, "", $2); print $2; exit}')"
        fi
        case "$temp_value" in ''|*[!0-9]*) temp_value="" ;; esac
        smart_entries="${smart_entries:+${smart_entries},}{\"device\":\"/dev/$(escape_json_value "$disk_name")\",\"health\":\"${health}\",\"temperature_celsius\":$(json_number_or_null "$temp_value"),\"reallocated_sectors\":$(json_number_or_null "$reallocated"),\"media_errors\":$(json_number_or_null "$media_errors")}"
      done <<EOF
$smart_disks
EOF
      if [ "$smart_usable" = "true" ]; then
        hardware_smart_json="{\"available\":true,\"disks\":[${smart_entries}]}"
      else
        append_error "hardware.storage_smart" "smartctl_unavailable_or_permission_denied"
        if [ -n "$smart_entries" ]; then
          hardware_smart_json="{\"available\":false,\"disks\":[${smart_entries}]}"
        fi
      fi
    fi
  fi

  edac_available="false"
  for edac_file in /sys/devices/system/edac/mc/mc*/ce_count /sys/devices/system/edac/mc/mc*/ue_count; do
    if [ -r "$edac_file" ]; then edac_available="true"; fi
  done
  if [ "$edac_available" = "true" ]; then
    edac_corrected="$(cat /sys/devices/system/edac/mc/mc*/ce_count 2>/dev/null | awk '{s+=$1} END {print s+0}')"
    edac_uncorrected="$(cat /sys/devices/system/edac/mc/mc*/ue_count 2>/dev/null | awk '{s+=$1} END {print s+0}')"
    hardware_ecc_json="{\"available\":true,\"corrected_total\":${edac_corrected:-0},\"uncorrected_total\":${edac_uncorrected:-0}}"
  else
    append_error "hardware.memory_ecc" "edac_unavailable"
  fi

  mce_corrected_total=0
  mce_available="false"
  for mce_file in /sys/devices/system/machinecheck/machinecheck*/corrected_error; do
    if [ -r "$mce_file" ]; then
      mce_value="$(cat "$mce_file" 2>/dev/null || echo 0)"
      case "$mce_value" in ''|*[!0-9]*) mce_value=0 ;; esac
      mce_corrected_total=$((mce_corrected_total + mce_value))
      mce_available="true"
    fi
  done
  mce_dmesg_events="null"
  dmesg_output="$(dmesg 2>/dev/null || true)"
  if [ -n "$dmesg_output" ]; then
    mce_dmesg_events="$(printf '%s\n' "$dmesg_output" | grep -ciE 'machine check|mce: \[Hardware Error\]' || true)"
    mce_available="true"
  fi
  if [ "$mce_available" = "true" ]; then
    hardware_mce_json="{\"available\":true,\"corrected_errors\":${mce_corrected_total},\"dmesg_mce_events\":${mce_dmesg_events}}"
  else
    append_error "hardware.cpu_mce" "mce_unavailable"
  fi

  if ! command -v ipmitool >/dev/null 2>&1; then
    append_error "hardware.ipmi" "missing_tool:ipmitool"
  else
    ipmi_out="$(ipmitool sensor list 2>/dev/null || true)"
    if [ -z "$ipmi_out" ]; then
      append_error "hardware.ipmi" "ipmitool_unavailable_or_permission_denied"
    else
      ipmi_total="$(printf '%s\n' "$ipmi_out" | grep -c '|' || true)"
      ipmi_abnormal=""
      ipmi_abnormal_count=0
      while IFS='|' read -r sensor_name sensor_reading sensor_unit sensor_status sensor_rest; do
        [ -n "$sensor_name" ] || continue
        sensor_name="$(trim_field "$sensor_name")"
        sensor_status="$(trim_field "$sensor_status")"
        sensor_status_lower="$(printf '%s' "$sensor_status" | tr '[:upper:]' '[:lower:]')"
        case "$sensor_status_lower" in ok|ns|"") continue ;; esac
        ipmi_abnormal_count=$((ipmi_abnormal_count + 1))
        if [ "$ipmi_abnormal_count" -le 20 ]; then
          ipmi_abnormal="${ipmi_abnormal:+${ipmi_abnormal},}{\"name\":\"$(escape_json_value "$sensor_name")\",\"status\":\"$(escape_json_value "$sensor_status")\",\"reading\":\"$(escape_json_value "$(trim_field "$sensor_reading")")\"}"
        fi
      done <<EOF
$ipmi_out
EOF
      hardware_ipmi_json="{\"available\":true,\"sensors_total\":${ipmi_total:-0},\"abnormal_count\":${ipmi_abnormal_count},\"abnormal_sensors\":[${ipmi_abnormal}]}"
    fi
  fi
fi

# 节点插件协同事实仅 k8s-node 角色采集，其他角色输出空对象。
node_plugins_json="{}"
if [ "$target_role" = "k8s-node" ]; then
  cni_conf_dir="${DEVOPS_CNI_CONF_DIR:-/etc/cni/net.d}"
  cni_bin_dir="${DEVOPS_CNI_BIN_DIR:-/opt/cni/bin}"
  cni_conf=""
  for candidate in "$cni_conf_dir"/*.conf "$cni_conf_dir"/*.conflist; do
    if [ -f "$candidate" ]; then
      cni_conf="$candidate"
      break
    fi
  done
  cni_json="{\"available\":false,\"config_file\":\"\",\"plugin\":\"\",\"cni_version\":\"\",\"pod_cidr\":\"\",\"binaries\":{}}"
  if [ -z "$cni_conf" ]; then
    append_error "cni" "cni_config_unavailable"
  else
    cni_plugin="$(grep -oE '"type"[[:space:]]*:[[:space:]]*"[^"]+"' "$cni_conf" 2>/dev/null | head -n 1 | sed -E 's/.*"([^"]+)"$/\1/')"
    cni_version="$(grep -oE '"cniVersion"[[:space:]]*:[[:space:]]*"[^"]+"' "$cni_conf" 2>/dev/null | head -n 1 | sed -E 's/.*"([^"]+)"$/\1/')"
    cni_pod_cidr="$(grep -oE '"(subnet|podCIDR|ipv4Subnet)"[[:space:]]*:[[:space:]]*"[^"]+"' "$cni_conf" 2>/dev/null | head -n 1 | sed -E 's/.*"([^"]+)"$/\1/')"
    if [ -z "$cni_plugin" ]; then
      append_error "cni" "cni_plugin_unavailable"
    else
      cni_binaries=""
      for bin_name in "$cni_plugin" loopback portmap; do
        [ -n "$bin_name" ] || continue
        case "$cni_binaries" in
          *"\"$(escape_json_value "$bin_name")\":"*) continue ;;
        esac
        bin_present="false"
        if [ -x "${cni_bin_dir}/${bin_name}" ]; then bin_present="true"; fi
        cni_binaries="${cni_binaries:+${cni_binaries},}\"$(escape_json_value "$bin_name")\":${bin_present}"
      done
      cni_json="{\"available\":true,\"config_file\":\"$(escape_json_value "$cni_conf")\",\"plugin\":\"$(escape_json_value "$cni_plugin")\",\"cni_version\":\"$(escape_json_value "$cni_version")\",\"pod_cidr\":\"$(escape_json_value "$cni_pod_cidr")\",\"binaries\":{${cni_binaries}}}"
    fi
  fi

  containerd_config="${DEVOPS_CONTAINERD_CONFIG:-/etc/containerd/config.toml}"
  crio_config="${DEVOPS_CRIO_CONFIG:-/etc/crio/crio.conf}"
  cri_runtime=""
  cri_config_file=""
  cri_sandbox=""
  cri_cgroup_raw=""
  cri_socket=""
  if [ -r "$containerd_config" ]; then
    cri_runtime="containerd"
    cri_config_file="$containerd_config"
    cri_sandbox="$(grep -E '^[[:space:]]*sandbox_image[[:space:]]*=' "$containerd_config" 2>/dev/null | head -n 1 | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//')"
    cri_cgroup_raw="$(grep -iE '^[[:space:]]*SystemdCgroup[[:space:]]*=' "$containerd_config" 2>/dev/null | head -n 1 | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]*$//')"
    cri_socket="$(grep -E '^[[:space:]]*address[[:space:]]*=' "$containerd_config" 2>/dev/null | head -n 1 | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//')"
    [ -n "$cri_socket" ] || cri_socket="/run/containerd/containerd.sock"
  elif [ -r "$crio_config" ]; then
    cri_runtime="crio"
    cri_config_file="$crio_config"
    cri_sandbox="$(grep -E '^[[:space:]]*sandbox_image[[:space:]]*=' "$crio_config" 2>/dev/null | head -n 1 | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//')"
    cri_cgroup_raw="$(grep -E '^[[:space:]]*cgroup_manager[[:space:]]*=' "$crio_config" 2>/dev/null | head -n 1 | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//')"
    cri_socket="$(grep -E '^[[:space:]]*listen[[:space:]]*=' "$crio_config" 2>/dev/null | head -n 1 | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//')"
    [ -n "$cri_socket" ] || cri_socket="/var/run/crio/crio.sock"
  fi
  cri_systemd="null"
  if [ "$cri_runtime" = "containerd" ]; then
    case "$(printf '%s' "$cri_cgroup_raw" | tr '[:upper:]' '[:lower:]')" in
      true) cri_systemd="true" ;;
      false) cri_systemd="false" ;;
    esac
  elif [ "$cri_runtime" = "crio" ]; then
    case "$(printf '%s' "$cri_cgroup_raw" | tr '[:upper:]' '[:lower:]')" in
      systemd) cri_systemd="true" ;;
      cgroupfs) cri_systemd="false" ;;
    esac
  fi
  cri_json="{\"available\":false,\"runtime\":\"\",\"sandbox_image\":\"\",\"systemd_cgroup\":null,\"socket_path\":\"\",\"config_file\":\"\"}"
  if [ -n "$cri_runtime" ]; then
    cri_json="{\"available\":true,\"runtime\":\"${cri_runtime}\",\"sandbox_image\":\"$(escape_json_value "$cri_sandbox")\",\"systemd_cgroup\":${cri_systemd},\"socket_path\":\"$(escape_json_value "$cri_socket")\",\"config_file\":\"$(escape_json_value "$cri_config_file")\"}"
  else
    append_error "cri" "cri_config_unavailable"
  fi

  kubelet_config="${DEVOPS_KUBELET_CONFIG:-/var/lib/kubelet/config.yaml}"
  kubelet_cgroup=""
  kubelet_network_plugin=""
  kubelet_resolv=""
  kubelet_pause=""
  kubelet_endpoint=""
  if [ -r "$kubelet_config" ]; then
    kubelet_cgroup="$(grep -E '^[[:space:]]*cgroupDriver[[:space:]]*:' "$kubelet_config" 2>/dev/null | head -n 1 | sed -E 's/^[^:]*:[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//')"
    kubelet_network_plugin="$(grep -E '^[[:space:]]*(networkPlugin|networkPluginName)[[:space:]]*:' "$kubelet_config" 2>/dev/null | head -n 1 | sed -E 's/^[^:]*:[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//')"
    kubelet_resolv="$(grep -E '^[[:space:]]*resolvConf[[:space:]]*:' "$kubelet_config" 2>/dev/null | head -n 1 | sed -E 's/^[^:]*:[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//')"
    kubelet_pause="$(grep -E '^[[:space:]]*pauseImage[[:space:]]*:' "$kubelet_config" 2>/dev/null | head -n 1 | sed -E 's/^[^:]*:[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//')"
    kubelet_endpoint="$(grep -E '^[[:space:]]*containerRuntimeEndpoint[[:space:]]*:' "$kubelet_config" 2>/dev/null | head -n 1 | sed -E 's/^[^:]*:[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//')"
  fi
  kubelet_flag_sources="/var/lib/kubelet/kubeadm-flags.env /etc/default/kubelet /etc/sysconfig/kubelet /etc/systemd/system/kubelet.service.d/*.conf"
  if [ -n "${DEVOPS_KUBELET_FLAGS_FILE:-}" ]; then
    kubelet_flag_sources="${DEVOPS_KUBELET_FLAGS_FILE} ${kubelet_flag_sources}"
  fi
  if [ -z "$kubelet_endpoint" ]; then
    kubelet_endpoint="$(grep -hoE -- '--container-runtime-endpoint=[^"[:space:]]+' $kubelet_flag_sources 2>/dev/null | tail -n 1 | cut -d= -f2-)"
  fi
  if [ -z "$kubelet_pause" ]; then
    kubelet_pause="$(grep -hoE -- '--pod-infra-container-image=[^"[:space:]]+' $kubelet_flag_sources 2>/dev/null | tail -n 1 | cut -d= -f2-)"
  fi
  if [ -n "$kubelet_endpoint$kubelet_pause$kubelet_cgroup" ]; then
    kubelet_json="{\"available\":true,\"config_file\":\"$(escape_json_value "$kubelet_config")\",\"cgroup_driver\":\"$(escape_json_value "$kubelet_cgroup")\",\"network_plugin\":\"$(escape_json_value "$kubelet_network_plugin")\",\"resolv_conf\":\"$(escape_json_value "$kubelet_resolv")\",\"pause_image\":\"$(escape_json_value "$kubelet_pause")\",\"runtime_endpoint\":\"$(escape_json_value "$kubelet_endpoint")\"}"
  else
    kubelet_json="{\"available\":false,\"config_file\":\"$(escape_json_value "$kubelet_config")\",\"cgroup_driver\":\"\",\"network_plugin\":\"\",\"resolv_conf\":\"\",\"pause_image\":\"\",\"runtime_endpoint\":\"\"}"
    append_error "kubelet" "kubelet_config_unavailable"
  fi
  node_plugins_json="{\"cni\":${cni_json},\"cri\":${cri_json},\"kubelet\":${kubelet_json}}"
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
  "node_plugins": ${node_plugins_json},
  "gpu": ${gpu_json},
  "network_link": ${network_link_json},
  "network_bandwidth": ${network_bandwidth_json},
  "hardware": {
    "inventory": ${hardware_inventory_json},
    "storage_smart": ${hardware_smart_json},
    "memory_ecc": ${hardware_ecc_json},
    "cpu_mce": ${hardware_mce_json},
    "ipmi": ${hardware_ipmi_json}
  },
  "tools": {${tools_entries}},
  "collection_errors": {${collection_errors}}
}
EOF
