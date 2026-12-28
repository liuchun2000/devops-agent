# Linux 宿主机采集清单

本文档定义 Linux 宿主机场景的最小采集清单，后续采集逻辑直接按此清单扩展。当前默认适用 Linux 宿主机；如有版本要求会单独注明。

## 目标识别

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `hostname` | 主机名 | 无 |
| `os_type` | 操作系统类型 | 无 |
| `os_version` | 操作系统版本 | 无 |
| `kernel_version` | 内核版本 | 无 |
| `virtualization_type` | 虚拟化识别结果，供宿主机/VM 判断使用 | `systemd-detect-virt` 可用时优先 |
| `environment_type` | 系统探测得到的环境类型，仅区分 `physical` / `vm`，不替代 `target_role` | 无 |
| `target_role` | 目标角色，支持 `physical` / `vm` / `k8s-node`，宿主机场景默认 `physical` | 无 |
| `os_profile` | 由 `/etc/os-release`（`ID`、`VERSION_ID`、`ID_LIKE`）归一化为 `os_family`（`debian`/`rhel7`/`rhel9`/`unknown`）、`os_profile`、`package_manager`（`apt-get`/`yum`/`dnf`/`unknown`）、`supported` | 无；未适配发行版记 `collection_errors.os_profile=unsupported_os` |
| `config_values.os_release_id`、`config_values.os_release_version_id`、`config_values.os_release_id_like` | `/etc/os-release` 原始字段，供 `os_profile` 归一化与核对 | 无 |

## 资源指标

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `cpu_usage_percent` | CPU 使用率 | 依赖 `top` |
| `memory_usage_percent` | 内存使用率 | 依赖 `free` |
| `disk_usage_percent` | 根分区使用率 | 依赖 `df` |
| `network_default_interface` | 默认网络出口接口 | 依赖 `ip route` |
| `network_rx_bytes` | 默认接口接收字节数 | Linux `/sys/class/net` |
| `network_tx_bytes` | 默认接口发送字节数 | Linux `/sys/class/net` |
| `partitions` | 全挂载点列表：`mountpoint`、`device`、`fstype`、`used_percent`、`inode_used_percent`、`disk_type`（`ssd`/`hdd`/`unknown`）、`virtual`；`df -P`/`df -i` 采集容量与 inode，`lsblk` 映射设备类型，`tmpfs`/`devtmpfs`/`overlay`/`squashfs` 标记 `virtual=true` 并由规则忽略 | 依赖 `df`；`lsblk` 可选；采集失败记 `collection_errors.partitions` |
| `network_link` | 默认网卡链路事实：`interface`、`speed_mbps`、`duplex`、`link`、`supported_max_mbps`（`ethtool` 解析，`Supported link modes` 取最大速率） | 依赖 `ethtool`；缺失记 `collection_errors.network_link=missing_tool:ethtool`，不支持记 `ethtool_unsupported` |
| `network_bandwidth` | 默认网卡吞吐采样：`interval_seconds`、`rx_rate_mbps`、`tx_rate_mbps`、`link_speed_mbps`、`utilization_percent`（按链路速率计算）；采样间隔默认 1 秒，可用 `DEVOPS_BANDWIDTH_SAMPLE_INTERVAL` 覆盖 | 依赖 `/sys/class/net/<iface>/statistics` 两次采样；失败记 `sampling_unavailable`/`counter_reset`/`link_speed_unavailable` |
| `gpu` | GPU 事实：`present`、`vendor`、`devices`（`index`、`name`、`utilization_percent`、`memory_used_mb`、`memory_total_mb`、`memory_usage_percent`、`temperature_celsius`、`ecc_uncorrected`）、`driver_version`；无 GPU 记 `present=false` 不报错 | NVIDIA 依赖 `nvidia-smi`（缺失记 `missing_tool:nvidia-smi`）；AMD 仅检测设备，缺 `rocm-smi` 记 `missing_tool:rocm-smi`，存在时记 `amd_metrics_not_supported` |
| `hardware` | 物理机硬件事实（仅物理事实采集，VM 输出空）：`inventory`（厂商/型号/BIOS/内存条与 CPU 插槽数）、`storage_smart`（各物理盘 `health`、`temperature_celsius`、`reallocated_sectors`、`media_errors`）、`memory_ecc`（`corrected_total`/`uncorrected_total`）、`cpu_mce`（`corrected_errors`、`dmesg_mce_events`）、`ipmi`（`sensors_total`、`abnormal_count`、`abnormal_sensors`） | `dmidecode`/`smartctl`/`ipmitool` 缺失记对应 `collection_errors` 的 `missing_tool:<tool>`；权限不足记 `*_permission_denied`/`*_unavailable` |
| `tools` | 可选工具存在性映射：`nvidia-smi`、`rocm-smi`、`ethtool`、`smartctl`、`ipmitool`、`dmidecode`、`lspci`，供规则层输出安装确认提示 | 无 |

## 当前生效参数

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `runtime.ulimit_nofile` | 当前会话打开文件数限制 | Bash `ulimit` |
| `runtime.ulimit_nproc` | 当前会话进程数限制 | Bash `ulimit` |
| `sysctl.net.ipv4.tcp_syncookies` | TCP SYN cookies | 无 |
| `sysctl.net.ipv4.ip_forward` | IPv4 转发 | 无 |
| `sysctl.fs.file-max` | 系统最大文件句柄 | 无 |
| `sysctl.fs.nr_open` | 单进程可打开 fd 上限 | 无 |
| `sysctl.net.core.somaxconn` | listen backlog 上限 | 无 |
| `sysctl.net.ipv4.tcp_max_syn_backlog` | SYN backlog 上限 | 无 |
| `sysctl.net.core.netdev_max_backlog` | 网卡 backlog 上限 | 无 |
| `sysctl.net.ipv4.ip_local_port_range` | 本地端口范围 | 无 |
| `sysctl.vm.swappiness` | 交换分区倾向 | 无 |
| `sysctl.vm.max_map_count` | 进程虚拟内存映射数量上限 | 无 |
| `sysctl.kernel.pid_max` | PID 上限 | 无 |
| `sysctl.fs.inotify.max_user_instances` | inotify 实例数上限 | 无 |
| `sysctl.fs.inotify.max_user_watches` | inotify watch 数上限 | 无 |

## 配置来源

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `config_values.sysctl_files` | `/etc/sysctl.conf` 与 `/etc/sysctl.d/*.conf` 中的相关配置项 | 无 |
| `config_values.limits_nofile`、`config_values.limits_nproc` | `/etc/security/limits.conf` 与 `/etc/security/limits.d/*.conf` 中的相关配置项 | PAM limits 可用 |
| `config_values.systemd_default_limit_nofile`、`config_values.systemd_default_limit_nproc` | `/etc/systemd/system.conf` 中 `DefaultLimitNOFILE`、`DefaultLimitNPROC` | systemd 主机 |

## 可配置阈值

阈值默认值见 `docs/k8s-cluster-check-design.md` 第 2 节，规则在 `details.thresholds` 输出实际生效值；单机 `check` 可用 `--thresholds-file` 覆盖，集群巡检使用配置中的 `thresholds`。

| 配置项 | 适用规则 | 默认 warn / fail |
| --- | --- | --- |
| `disk_usage_percent` | `resource.disk_usage`、`resource.partition_usage`（含 inode） | 85 / 90 |
| `bandwidth_usage_percent` | `resource.bandwidth_usage` | 80 / 90 |
| `gpu_temperature_celsius` | `resource.gpu_health` | 80 / 90 |
| `gpu_memory_usage_percent` | `resource.gpu_health` | 90 / 95 |
| `hdd_temperature_celsius` | `hardware.smart` | 45 / 55 |

## 说明

- 采集阶段同时看当前生效值和配置来源，但不在此阶段做修复。
- 修复阶段应同时修改当前生效值和持久化配置，确保无需重启即可生效，且重启后仍保持有效。
- `tool_whitelist.<tool>=true` 仅代表已确认可安装对应工具；阶段 3 仅在规则结果中输出缺失与确认状态，不执行包安装。
- 采集脚本支持 `DEVOPS_OS_RELEASE_FILE`、`DEVOPS_BANDWIDTH_SAMPLE_INTERVAL`、`DEVOPS_NET_STATS_ROOT`（以及 k8s-node 的 `DEVOPS_CNI_CONF_DIR`、`DEVOPS_CNI_BIN_DIR`、`DEVOPS_CONTAINERD_CONFIG`、`DEVOPS_CRIO_CONFIG`、`DEVOPS_KUBELET_CONFIG`、`DEVOPS_KUBELET_FLAGS_FILE`）用于测试或非标准路径核对，生产默认值不变。
