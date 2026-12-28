# K8s 集群两层检查与全量能力扩展设计

## 1. 目标与边界

解决“只连一个 k8s master 能否检查集群健康状况”的能力缺口，并在此基础上集成硬件巡检、GPU/带宽、多分区磁盘、OS 版本差异适配、k8s 集群/etcd/apiserver/CNI/CRI 配置检查、批量无人值守修复与 Ansible 编排。

k8s 检查拆为两层：

- **通道 A（控制面层）**：只需一个可访问 apiserver 的 master 入口，通过 Kubernetes API 与 master 本机文件检查集群级状态。不要求 SSH 到每个 node。
- **通道 B（节点层）**：由通道 A 枚举出的 node 列表驱动，逐节点复用现有 `k8s-node` 单机检查链路，覆盖 OS 资源、sysctl 生效值、CNI/CRI 本机配置与节点参数修复。

统一的架构约束：

- 不改变 `TargetRole` 三值枚举（`physical`、`vm`、`k8s-node`），不新增第四个 `target_role`；集群巡检以 `scope` 字段和独立入口表达。
- 不修改现有单机 `check` / `plan-fix` / `apply-fix` 的字段语义，新增内容一律追加字段，既有 `check_id` 保持原语义。
- 分层严格遵守 `AGENTS.md`：`detectors/` 只采集、`checks/` 只判定、`remediations/` 只修复、`metrics/` 只定义清单；批量编排逻辑独立放 `src/orchestration/`，不混入前三层。
- 采集失败记入结构化 `collection_errors`，规则输出 `status=error` + `suggested_fix=unknown`，不静默兜底、不因单项失败中断。
- 依赖包遵循白名单与用户确认机制，不静默安装；密码、token、私钥不写入结果、`oplog/` 或 `experience/`。

### 能力阶段映射

`AGENTS.md` 明确当前 V1 以 `local`/`ssh` 为主、优先完成 Linux 下 `physical`/`vm`/`k8s-node` 最小闭环，不优先引入 Ansible 与批量无人值守修复，不扩展复杂硬件巡检。因此本文是分阶段演进设计，不把全部能力压进 V1：

| 能力 | 归属阶段 | 说明 |
| --- | --- | --- |
| 通道 A 集群级只读检查 | V1.5 | 只连一个 master 即可产出集群健康报告 |
| 通道 B 节点枚举与汇总 | V1.5 | 复用现有 `k8s-node` 9 条规则 |
| 多分区磁盘、OS 版本差异适配 | V1.5 | 采集与判定层增强，不破坏既有 `check_id` |
| GPU/带宽、硬件巡检 | V2 | 依赖确认安装工具包与阈值经验积累 |
| apiserver/etcd/CNI/CRI 配置检查 | V2 | 清单驱动，协同参数只读判定 |
| 受控批量修复（Python 侧） | V2 | 前置：密码脱敏 + 修复命令白名单 |
| 无人值守修复 + Ansible 编排 | V3 | 前置：风险分级、灰度、回滚与审计完善 |

## 2. 配置模型

新增 `K8sClusterConfig`（放在 `src/core/models.py`，仅追加，不改动已有 dataclass）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `cluster_name` | `str` | 集群标识，用于结果 `cluster` 字段与日志 |
| `entry_mode` | `str` | `master_ssh` / `direct_api` / `auto`，默认 `auto`；两种入口均支持 |
| `api_server` | `str \| None` | apiserver 地址，如 `https://<master>:6443`；为空时从 master 的 kubeconfig 读取 |
| `kubeconfig` | `str \| None` | master 上的 kubeconfig 路径；仅引用路径，不读取明文 token 到结果 |
| `api_token_ref` | `str \| None` | `direct_api` 模式下的凭证引用（本地文件路径或环境变量名），不写明文 token |
| `master` | `TargetConfig \| None` | master 的 SSH 入口配置，用于读取 kubeconfig 与静态 Pod manifest |
| `node_scope` | `str` | `all` / `explicit` / `none`，默认 `none`（仅控制面） |
| `explicit_nodes` | `list[str]` | `node_scope=explicit` 时指定的节点名或 IP |
| `node_ssh_template` | `dict[str, Any]` | 节点统一 SSH 凭证模板（user、port、jump_host 引用），不含可提交明文密码 |
| `node_credential_exceptions` | `dict[str, str]` | 例外节点到 `third-depend/` 连接配置文件的映射，优先级高于模板 |
| `tool_whitelist` | `dict[str, bool]` | 可选工具包安装白名单与用户确认结果，如 `nvidia-smi`、`smartctl` |
| `thresholds` | `dict[str, Any]` | 按业务场景可配置的阈值，覆盖温度、带宽、磁盘使用率等 |
| `max_nodes` | `int` | 单集群最大检查节点数，默认 50；超出时要求显式调整配置 |
| `api_timeout` / `node_timeout` | `int` | apiserver 与节点 SSH 超时（秒），默认 15 / 30 |

配置文件放在 `third-depend/`，沿用 `--connection-file` 目录约定，同时提供脱敏示例 `third-depend/k8s-cluster.example.json`；真实配置不纳入版本管理。

阈值可配置约定（默认值仅在配置缺失时生效，且需在 `details` 中输出实际使用的阈值）：

| 配置项 | 默认 warn / fail | 适用能力 |
| --- | --- | --- |
| `disk_usage_percent` | 85 / 90 | 根分区、多分区、inode |
| `bandwidth_usage_percent` | 80 / 90 | 网卡实际吞吐 |
| `gpu_temperature_celsius` | 80 / 90 | GPU 温度 |
| `gpu_memory_usage_percent` | 90 / 95 | GPU 显存 |
| `etcd_db_usage_percent` | 80 / 90 | etcd 配额 |
| `hdd_temperature_celsius` | 45 / 55 | 硬件 SMART 温度 |

## 3. 通道 A：控制面层

### 3.1 采集方式与两种入口

`src/detectors/k8s_cluster.py` 只负责事实采集，同时支持两种集群入口：

- `master_ssh`：复用现有 SSH 执行器登录 master，通过 `curl` 调用 apiserver REST API（使用 kubeconfig 中的认证信息，命令回显时脱敏），并读取 master 本机静态 Pod manifest 与证书文件（`/etc/kubernetes/manifests/*.yaml` 等）。该模式能覆盖全部控制面采集组。
- `direct_api`：从本地或指定执行环境直连 `api_server`，凭证来自 `api_token_ref`。仅能覆盖 apiserver REST API 提供的采集组；master 本机文件类采集组（静态 Pod manifest、证书文件）记为 `collection_errors[group]="requires_master_ssh"`，相关规则输出 `error` + `unknown`，不猜测。
- `auto`：配置了 `master` 走 `master_ssh`，否则走 `direct_api`。

`kubectl`、`etcdctl` 作为可选增强，不列为必需依赖；若后续需要，按 `AGENTS.md` 白名单与用户确认后再安装，不静默安装。

采集项定义见新增清单 `metrics/linux-k8s-cluster-metrics.md`：

| 采集组 | 事实来源 | 关键字段 |
| --- | --- | --- |
| `api_status` | `/readyz`、`/livez`、`/version` | `ready`、`live`、`git_version` |
| `nodes` | `/api/v1/nodes` | `name`、`internal_ip`、`ready`、`kubelet_version`、`os_image`、`container_runtime_version`、`taints`、`unschedulable`、`conditions` |
| `control_plane` | `/apis/coordination.k8s.io/v1/namespaces/kube-system/leases` + 静态 Pod manifest | `scheduler_lease`、`controller_manager_lease`、`apiserver_flags`、`controller_manager_flags`、`scheduler_flags`、`etcd_flags` |
| `etcd` | `etcdctl endpoint health/status`（可用时）或 apiserver 侧成员状态 | `members`、`healthy_members`、`leader`、`db_size`、`db_quota`、`snapshot_interval`、`peer_client_cert_auth`、`data_dir_usage` |
| `workloads` | `/apis/apps/v1/namespaces/kube-system/daemonsets` 与 pods | `daemonsets`（desired/ready/available）、`pod_phases` |
| `events` | `/api/v1/namespaces/kube-system/events` | 近期 Warning 事件按 reason 聚合，保留 top N |
| `certificates` | master 证书文件有效期（可选） | `component`、`not_after` |
| `networking` | `/api/v1/namespaces/kube-system/configmaps`、`/apis/apps/v1` 中 CNI DaemonSet | `pod_cidr`、`service_cidr`、`cni_plugin`、`vxlan_or_ipip_mode` |

任一采集组失败只记入 `collection_errors[group]`，不中断后续采集；缺字段按同样方式记录，不抛 `KeyError`。

### 3.2 规则集

新增 `src/checks/k8s_cluster/cluster_checks.py`，每条实现统一 `run(context, cluster_info)` 接口并输出标准 `CheckResult`：

| check_id | 判定逻辑 | 异常状态 | suggested_fix |
| --- | --- | --- | --- |
| `cluster.api_ready` | `/readyz` 与 `/livez` 均正常 | `fail` / `error` | `false` |
| `cluster.node_ready` | 所有 Node `Ready=True`，列出异常节点与条件 | `fail` / `error` | `false`（需人工定位 kubelet/网络） |
| `cluster.version_skew` | kubelet 与 apiserver 小版本差不超过 1，超出给出提示 | `warn` | `false` |
| `cluster.control_plane_leases` | scheduler / controller-manager leader lease 正常 | `fail` / `error` | `false` |
| `cluster.etcd_health` | 成员全部健康；db 使用率 `>=80%` warn、`>=90%` fail；成员数为奇数 | `warn` / `fail` / `error` | `false`（需人工压缩或扩容） |
| `cluster.etcd_config` | 成员间配置一致、启用 peer/client 证书认证、数据目录所在磁盘使用率低于阈值 | `warn` / `fail` / `error` | `false` |
| `cluster.apiserver_config` | 授权模式含 `Node,RBAC`、未启用 `--insecure-port`、service-cluster-ip-range 与 podCIDR 不重叠、etcd 对端证书配置存在 | `warn` / `fail` / `error` | `false` |
| `cluster.kube_system_workloads` | kube-system DaemonSet 的 `desiredNumberScheduled == numberReady` | `warn` / `fail` / `error` | `false` |
| `cluster.event_warnings` | 近期 Warning 事件聚合并提示 | `info` / `warn` | `false` |

规则约定：

- `target` 使用集群标识（`cluster_name` 或 `api_server`），`environment_type` 保持 master 的 `classify_environment()` 探测事实，不另造语义。
- `details` 输出阈值与实际值、异常节点列表；采集失败的组输出 `status=error`、`suggested_fix=unknown`、`details.collection_error`。
- 涉及多参数协同（如 apiserver CIDR 与 CNI 配置、etcd 成员与证书）时，规则只报告协同不一致的事实与可能原因，不自动改写配置，符合 `AGENTS.md` 对协同参数的约束。
- 遵循 `docs/rule-guidelines.md`：集群级规则全部为只读建议，不设置 `can_auto_fix=True`。

## 4. 通道 B：节点层

### 4.1 节点枚举与连接

1. 默认 `node_scope=none`，仅执行通道 A 控制面检查；显式设为 `all` 时才从 `ClusterInfo.nodes` 枚举全部节点，`explicit` 时按名称/IP 过滤。
2. 超过 `max_nodes` 时拒绝执行并提示调整配置，避免误扫大集群。
3. 每个节点构造独立 `ExecutionContext`：`target=TargetConfig(mode=SSH, host=internal_ip, role=TargetRole.K8S_NODE, ...)`；凭证默认取 `node_ssh_template`，`node_credential_exceptions[node_name]` 命中的节点按例外连接配置覆盖，跳板机复用 `SSHHopConfig`。
4. 调用现有 `AgentService.check(context)`，完全复用 `collect_system_info.sh`、`build_checks_for_role(TargetRole.K8S_NODE)` 与现有节点规则，不复制规则实现。

实现约定：`node_ssh_template` 支持 `password_ref`（`env:VAR` 或 `third-depend/` 下文件路径）解析运行期密码，也支持 dict 或连接配置引用的 `jump_host`；`node_credential_exceptions` 按节点名（或 IP）命中 `third-depend/` 连接配置时覆盖模板，host 固定为节点 `internal_ip`、role 固定为 `k8s-node`；`node_scope=explicit` 在 API 不可达或显式值不在节点列表中时按显式值独立尝试，失败记入不可达错误，不静默跳过。

### 4.2 不可达节点降级

节点 SSH 失败、超时或采集异常时：

- 在该节点条目记录 `error`（错误码 + 脱敏后的原因），`check` 为 `null`；
- 顶层 `node_collection_errors[node_name]` 记录同样错误，沿用现有 `collection_errors` 契约；
- 继续处理其它节点，不中断整体巡检；
- 汇总 `summary` 明确区分 `checked_nodes`、`unreachable_nodes` 与 `issue_nodes`，避免把“未采集”当成“正常”。

通道 A 与通道 B 的结论相互独立：即使所有节点不可达，集群级结果仍有效；即使 API 不可用但配置了 `explicit_nodes`，节点层仍可独立执行。

### 4.3 节点级 CNI/CRI/kubelet 配置检查

在 `metrics/linux-k8s-node-metrics.md` 追加节点本机清单，由 `collect_system_info.sh` 按 `k8s-node` 角色补充采集：

| 采集组 | 事实来源 | 关键字段 |
| --- | --- | --- |
| `cni` | `/etc/cni/net.d/*.conf`、CNI 二进制目录 | `plugin`、`cni_version`、`binaries`、`pod_cidr` |
| `cri` | `/etc/containerd/config.toml` 或 `/etc/crio/crio.conf` | `runtime`、`sandbox_image`、`systemd_cgroup`、`socket_path` |
| `kubelet` | `/var/lib/kubelet/config.yaml`、systemd service 参数 | `cgroup_driver`、`network_plugin`、`resolv_conf`、`pause_image` |

新增加入 `src/checks/k8s_node/` 的规则（与 `build_checks_for_role(TargetRole.K8S_NODE)` 合并装配）：

| check_id | 协同判定逻辑 | suggested_fix |
| --- | --- | --- |
| `k8s.cni_plugin_config` | CNI 插件名称与 kubelet `network_plugin` 一致；Pod CIDR 与集群 `pod_cidr` 一致；CNI 二进制存在 | `false` |
| `k8s.cri_systemd_cgroup` | containerd/crio 的 `SystemdCgroup` 与 kubelet `cgroupDriver` 均为 `systemd` | `false` |
| `k8s.cri_sandbox_image` | CRI `sandbox_image` 与 kubelet `pause_image` 一致 | `false` |
| `k8s.kubelet_runtime_socket` | kubelet 配置的 runtime endpoint 与 CRI socket 路径一致 | `false` |

这些项先在 `metrics/` 定义清单再做采集与判定；未采集到的项按 `collection_errors` 输出 `unknown`，不猜测。协同参数不一致时只报告双方实际值与影响，不自动修改。

## 5. 输出结构契约

新增 `AgentService.check_cluster(cluster_config)`，输出在现有 `check` 结构上追加字段：

```json
{
  "cluster": "prod-main",
  "scope": "k8s-cluster",
  "target_role": "k8s-node",
  "environment_type": "physical",
  "control_plane": {
    "api_status": {},
    "nodes": [],
    "control_plane": {},
    "etcd": {},
    "workloads": {},
    "events": [],
    "certificates": {},
    "networking": {}
  },
  "collection_errors": {},
  "results": [],
  "nodes": [
    {
      "name": "node-1",
      "internal_ip": "10.0.0.2",
      "api_ready": true,
      "check": {},
      "error": null
    }
  ],
  "node_collection_errors": {},
  "summary": {
    "total_nodes": 3,
    "checked_nodes": 2,
    "unreachable_nodes": 1,
    "issue_nodes": 1
  }
}
```

兼容策略：

- `target_role` 仍为三值枚举，此处 `k8s-node` 表示节点层使用的规则集；`scope=k8s-cluster` 表示本次是集群巡检，单机 `check` 输出不含 `scope` 或为 `single`。
- `results` 保存集群级 `CheckResult`，保持与现有 `parse_check_results()` 兼容。
- 节点级结果挂在 `nodes[].check.results`，与现有单机 `check` 输出同构。

### 修复链路

- 新增 `parse_cluster_check_results(payload)`，聚合 `results` 与 `nodes[].check.results`，保留每条结果的 `target`（节点 IP）与 `fix_plan` 所需的 `details`；现有 `parse_check_results()` 保持不动。
- `plan-fix` 根据 `scope` 分发：单机结果走原逻辑，集群结果走聚合逻辑，产出带 `target` 的 `FixPlanItem` 列表。
- **V1.5 阶段 `apply-fix` 仍按单节点执行**：用户按 `FixPlanItem.target` 逐节点运行现有 `apply-fix --target <node>`；按 `target` 自动路由批量执行见第 7 节（阶段 4 已通过 `apply-fix-cluster` 落地，单机 `apply-fix` 保持不变）。

## 6. 主机侧扩展能力

阈值与工具包白名单均按业务场景可配置，配置入口为 `K8sClusterConfig.thresholds` 与 `tool_whitelist`（单机模式沿用同等配置结构）。工具包不在默认白名单时，先提示用户确认再安装；阈值在 `details` 中输出实际生效值，便于核对。

实现落点：阈值定义与校验在 `src/checks/thresholds.py`（`DEFAULT_THRESHOLDS` 默认 6 组 warn/fail，非法键/缺项/`warn>=fail` 抛 `ConfigurationError`）；集群模式由 `K8sClusterConfig.thresholds` 注入 `ExecutionContext.thresholds`，单机模式通过可选参数 `--thresholds-file <json>` 注入，未传入时使用默认值，不改变既有参数行为。工具白名单确认逻辑在 `src/checks/tool_whitelist.py`：阶段 3 仅输出 `tool_confirmation`（`missing_tools`、`tool_whitelist.<tool>.confirmed`、`config_key`、`install_policy=stage3_detect_only`）与 `tool_missing_hint` 文案，不执行安装，实际安装留待阶段 4 批量执行。

### 6.1 多分区磁盘

现有 `resource.disk_usage` 只针对根分区 `/`，保持其 `check_id` 与阈值不变以维持向后兼容；新增全分区采集与规则：

- 采集：`df -P` 全挂载点、`df -i` inode 使用率、`lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT,ROTA,MODEL` 映射设备类型（SSD/HDD），排除 `tmpfs`、`devtmpfs`、`overlay` 等虚拟文件系统或单独标记 `virtual=true`。
- 新增 `resource.partition_usage`：逐真实分区判定使用率，阈值 `>=85%` warn、`>=90%` fail，inode 使用率 `>=85%` warn；`details` 输出 `mountpoint`、`device`、`fstype`、`used_percent`、`inode_used_percent`、`threshold`。
- 修复建议仅提示清理或扩容，不自动执行。

实现落点：采集在 `collect_system_info.sh`（`df -PT` 优先、回退 `df -P`，结合 `df -i -P` 与 `lsblk` 生成 `partitions`），解析与默认值在 `SystemDetector`，规则为 `src/checks/physical/basic_checks.py` 中的 `PartitionUsageCheck`，加入物理机/VM/k8s-node 基础规则集。

### 6.2 OS 版本差异适配

新增 `src/detectors/os_profile.py`，基于 `/etc/os-release`（`ID`、`VERSION_ID`、`ID_LIKE`）归一化为 `os_family`、`os_profile`、`package_manager`，追加到 `SystemInfo`，不改动既有字段：

| os_family / os_profile | 覆盖发行版 | 差异适配点 |
| --- | --- | --- |
| `debian` | Debian、Ubuntu | `apt-get` 安装工具包；`/etc/sysctl.d/` 持久化；`systemd-detect-virt` 可用 |
| `rhel7` | CentOS 7、RHEL 7 | `yum` 安装；`top -bn2 -d 1` 需验证 busybox/top 版本；`systemd-detect-virt` 可能缺失，回退 `/proc/cpuinfo` + `dmidecode`；SELinux enforcing 对写 `/etc/sysctl.d` 的影响 |
| `rhel9` | CentOS Stream 9、RHEL 9、Rocky/Alma 9 | `dnf` 安装；`sysctl --system` 与 `/etc/sysctl.d/` 持久化；nftables 默认栈 |
| `unknown` | 其它 Linux | 仍执行通用采集，记 `collection_errors["os_profile"]="unsupported_os"`，规则层标注环境未适配 |

差异收敛原则：

- 规则层阈值与判定逻辑保持 OS 无关，避免按 OS 复制规则；
- OS 差异只体现在 `detectors/` 的命令回退与 `remediations/` 的命令生成（包管理器、路径、服务名）；
- 现有 `classify_environment()` 继续只表达虚拟化事实，不与 `os_profile` 混淆。

实现落点：`collect_system_info.sh` 从 `/etc/os-release` 采集 `ID`/`VERSION_ID`/`ID_LIKE` 到 `config_values`，`src/detectors/os_profile.py` 归一化并由 `SystemDetector` 写入 `SystemInfo.os_profile`；未适配发行版记 `collection_errors.os_profile=unsupported_os`。`systemd-detect-virt` 缺失时按 `/proc/cpuinfo` Hypervisor vendor、`/sys/class/dmi/id/product_name` 与可选 `dmidecode` 回退识别虚拟化类型。

### 6.3 GPU 与带宽

| 能力 | 采集来源 | 判定规则 | 边界处理 |
| --- | --- | --- | --- |
| NVIDIA GPU | `nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,ecc.errors.uncorrected.aggregate.total,driver_version --format=csv,noheader,nounits` | 温度 `>=80℃` warn、`>=90℃` fail；显存使用率 `>=90%` warn；ECC 不可纠正错误 `>0` fail | 无 GPU 时记 `gpu_present=false`，不报 `error` |
| AMD GPU | `rocm-smi --showuse --showmemuse --showtemp`（可选） | 同上阈值 | 工具缺失记 `collection_errors` |
| 网卡链路带宽 | `ethtool <default_iface>` 的 `speed`、`duplex`、`link` | 链路未 up 或双工不匹配 fail；实测速率低于网卡能力（如万兆口降为千兆）warn | 虚拟网卡/容器网卡缺 `ethtool` 支持时记 `unknown` |
| 实际吞吐 | `/sys/class/net/<iface>/statistics/{rx,tx}_bytes` 间隔采样，复用 `top -bn2 -d 1` 的双采样式 | 带宽使用率按接口能力计算，`>=80%` warn、`>=90%` fail；`details` 输出速率与阈值 | 采样间隔不足时记 `collection_errors`，不把 0 当正常 |

新增指标按 `target_role` 区分：`physical` 全量采集；`vm` 不采集宿主机硬件与 GPU 直通以外的事实，避免把物理机指标误套到 VM，符合 `AGENTS.md`“不得因复用而抹平指标差异”。

实现落点：采集逻辑统一在 `src/shell/collect_system_info.sh`（`tools`、`gpu`、`network_link`、`network_bandwidth` 输出），解析在 `SystemDetector`（`_optional_dict_field` 容错缺字段），规则在 `src/checks/physical/extended_checks.py`：

- `resource.gpu_health`：合并为 1 条规则，阈值 `gpu_temperature_celsius`（80/90）与 `gpu_memory_usage_percent`（90/95）；无 GPU 输出 PASS 并记 `details.gpu_present=false`，有 GPU 无设备指标记 `error`，AMD GPU 因 `rocm-smi` 指标未结构化解析记 `amd_metrics_not_supported` 提示，后续按需扩展。
- `resource.network_link`：`link=false` 或半双工 fail，协商速率低于 `supported_max_mbps` warn，缺少 `ethtool` 或虚拟网卡不支持记 `error`/`unknown`。
- `resource.bandwidth_usage`：按链路速率计算利用率，阈值 `bandwidth_usage_percent`（80/90）；链路速率未知时记 `link_speed_unavailable`，不把 0 当正常。
- 测试与非标准环境路径通过环境变量覆盖：`DEVOPS_NET_STATS_ROOT`、`DEVOPS_BANDWIDTH_SAMPLE_INTERVAL`。

### 6.4 硬件巡检

仅对 `physical` 角色启用，按 `metrics/linux-host-metrics.md` 追加硬件清单，并由 `collect_system_info.sh` 采集：

| 采集组 | 事实来源 | 判定规则 |
| --- | --- | --- |
| `dmidecode` | 厂商、型号、BIOS 版本、内存条与 CPU 插槽 | 仅事实记录，输出 `summary` 供资产核对 |
| `storage_smart` | `smartctl -a <disk>`（NVMe/SATA/SAS） | SMART `PASSED=false` 或增大重映射扇区数 → fail；建议换盘，不自动修复 |
| `memory_ecc` | `/sys/devices/system/edac/mc/mc*/csrow*/ce_count`、`ue_count` | 不可纠正错误 `>0` → fail；可纠正错误持续增长 → warn |
| `cpu_mce` | `/sys/devices/system/machinecheck/*/corrected_error`、内核 MCE 日志 | 存在 MCE 记录 → warn/fail，提示检查硬件 |
| `ipmi` | `ipmitool sensor list`（可选） | 温度/风扇/电源处于 non-normal → fail |

依赖工具（`dmidecode`、`smartmontools`、`ipmitool`、`edac-utils`）不在默认白名单，先提示用户确认安装；`sudo` 权限不足或工具缺失时记入 `collection_errors`，规则输出 `error` + `unknown`。硬件类问题一律不提供自动修复。

实现落点：采集在 `collect_system_info.sh` 的 `hardware` 段（`is_physical_host` 判定为物理事实时才采集，VM 下不采集），规则在 `src/checks/physical/hardware_checks.py`，每类 1 条共 5 条：`hardware.inventory`、`hardware.smart`、`hardware.memory_ecc`、`hardware.cpu_mce`、`hardware.ipmi`，全部 `suggested_fix=false` / `can_auto_fix=false`。规则装配在 `build_checks_for_role(role, environment_type)` 中按 `role != vm` 且探测 `environment_type != "vm"` 过滤：VM 不装配硬件规则。硬盘温度使用阈值 `hdd_temperature_celsius`（45/55）。

## 7. 批量无人值守修复与 Ansible 编排

这是 `AGENTS.md` 当前 V1 边界外能力，按两步演进，且必须满足安全前置条件。

### 7.1 前置条件与命令策略（先黑名单，最终黑名单 + 白名单）

按“先禁止明确危险的操作，再收敛到只允许已定义动作”的顺序推进：

1. **命令黑名单（初始版本，已落地）**：`src/remediations/command_policy.py` 定义 `CommandPolicy` 与 `DEFAULT_DENYLIST`，`apply-fix` 在 `--confirm` 校验后、执行前逐项校验；命中黑名单即抛 `FixPlanError` 并立即停止，不执行任何命令、不写 `oplog/`。校验前展开 `sh -c '...'` / `bash -c '...'` 内层命令，避免嵌套绕过。
2. **命令白名单（已落地）**：`CommandPolicy` 默认启用双控——命令必须同时「不命中黑名单」且「与 `DEFAULT_ALLOWLIST` 中的完整修复命令完全一致」。白名单以 `remediations/` 中已定义的修复命令与受控工具安装命令（`tool_install.py` 生成的 4 个包 × 3 种包管理器）为集合，整条命令 `fullmatch` 校验，阻止执行计划 JSON 中任意篡改或拼接的命令；`allowlist=()` 可显式关闭白名单仅保留黑名单。
3. **SSH 密码脱敏（已落地）**：`CommandResult.command` 不得携带明文 `TARGET_PASSWORD` / `JUMP_PASSWORD`，`oplog/`、经验记录与修复结果 JSON 落盘/输出前统一脱敏。
4. **变更审计与回滚（已落地）**：sysctl 修复命令在修改前将 `/etc/sysctl.conf`、`/etc/sysctl.d/` 等现有文件备份为 `<原路径>.devops-agent.bak`；`FixPlanItem` 与 `oplog/` 记录 `backup_files` 与按实际值生成的 `rollback_command`。
5. **风险分级（已落地，阶段 4 已消费）**：每个 `RemediationDefinition` 与 `FixPlanItem` 包含 `risk_level`（`low` / `medium` / `high`），`apply-fix-cluster --unattended` 仅允许 `low` 级白名单项，其余进入 `skipped_items`。

初始黑名单（`DEFAULT_DENYLIST`）覆盖范围：

| 类别 | 典型禁止模式 | 原因 |
| --- | --- | --- |
| 递归删除 | `rm -r`、`rm -rf`、`rm -fr` | 不可逆数据丢失 |
| 磁盘与分区 | `mkfs*`、`wipefs`、`fdisk`、`parted`、`shred`、`dd if=` | 破坏分区表或覆盖块设备 |
| 关机重启 | `shutdown`、`reboot`、`halt`、`poweroff`、`init 0/6` | 中断业务 |
| 账号与权限 | `useradd`/`userdel`/`usermod`/`passwd`、`chmod 777` | 权限与账号篡改 |
| 网络与防火墙 | `iptables/ip6tables/nft -F/-X/-Z`、`ip link set`、`nmcli device disconnect` | 网络中断 |
| 关键服务 | `systemctl stop/disable/mask/restart` 作用于 sshd/kubelet/containerd/docker/crio/network/firewalld/etcd/kube-apiserver | 集群或主机失联 |
| 包管理 | `apt/yum/dnf/rpm` 的 remove/purge/erase/autoremove/upgrade | 破坏运行环境 |
| 进程与内核模块 | `kill -9`、`pkill -9`、`killall -9`、`rmmod`、`modprobe -r` | 强制中断或卸载关键模块 |
| 关键文件覆写 | `>` / `>>` 指向 `/etc/passwd`、`/etc/shadow`、`/etc/fstab`、`/etc/sudoers`、`/etc/ssh/`、`/boot/`、`/proc/sys/` | 破坏系统认证、启动或内核参数 |
| 远端执行与容器破坏 | `nc -e`、`bash -i`、`curl\|sh`、`kubectl/oc delete`、`kubeadm reset`、`etcdctl del` | 反弹 shell 或删除集群资源 |
| 挂载与 SELinux | `mount`、`umount`、`swapoff`、`setenforce 0` | 改变存储状态或关闭安全策略 |
| 空命令 | 空白或空字符串 | 避免执行无意义命令 |

黑名单按正则匹配，兼顾误报控制：现有 5 条 sysctl 修复命令中的 `sed -i`、`>> /etc/sysctl.d/99-devops-agent.conf` 不在禁止范围内。

### 7.2 阶段 A：受控批量修复（Python 侧，不引入 Ansible）

- 新增 `src/orchestration/batch_runner.py`，消费聚合后的 `FixPlanItem` 列表，按 `item.target` 路由到对应 `ExecutionContext`，复用现有 `BaseExecutor` 与 `apply_fix()`，不复制执行逻辑。
- 显式参数：`--unattended`、`--batch-size`、`--max-failure`、`--canary`，默认全部关闭；`docs/fix-confirmation.md` 需同步增加无人值守模式的授权与审计要求。
- 执行策略：按白名单过滤 → 风险分级过滤 → 灰度（先 1 台 canary，观察后继续）→ 分批执行 → 失败即停并保留未完成清单 → 输出逐节点结果与回滚提示。
- 并发控制：默认串行；开启并发时限制最大并发数，避免对生产集群同时施压。

实现落点（已完成）：

- 入口新增 `apply-fix-cluster --config <集群配置> --input <plan-fix 输出> --output <结果> --confirm [--unattended] [--canary] [--batch-size N] [--max-failure N] [--install-confirmed-tools --check-result <check-k8s 输出>]`，单机 `apply-fix` 参数与行为完全不变。
- `AgentService` 抽出单条执行 `_execute_fix_item()`；`apply_fix()` 保持失败抛 `FixPlanError`，新增 `apply_fix_node()` 返回逐项结果且失败项后停止不抛异常；新增 `install_tool()` 执行受控工具安装并写 `oplog`。
- 可自动安装工具与包管理器命令集中在 `src/remediations/tool_install.py`（`ethtool`、`smartctl`、`dmidecode`、`ipmitool` 对应包；`apt-get`/`yum`/`dnf`），其完整命令纳入 `CommandPolicy` 白名单；`nvidia-smi`/`rocm-smi` 永不自动安装，仅记录 `manual_install_required`。
- 工具安装双控：CLI `--install-confirmed-tools` 且 `tool_whitelist.<tool>=true`；单包安装失败记录到 `tool_install.failed` 后继续修复，不中断节点。
- canary 语义：首个可执行节点成功自动继续；失败立即停止，剩余节点进入 `pending_items` 待人工复核后重跑（不提供失败后自动或交互继续）。
- 失败即停与未完成清单：失败节点内失败项之后的条目与未达到执行条件的节点全部记入 `pending_items`；`--max-failure` 按失败节点计数。
- 串行执行：阶段 4 不做并发，`--batch-size` 仅控制分批边界与失败停止检查；并发留待后续评估。
- 审计：日志时间戳改为微秒级避免同秒覆盖；单条修复 `modify-fix-*.log`、工具安装 `modify-install-tool-<tool>-*.log`、批量摘要 `modify-apply-fix-batch-*.log`。
- 测试与文档：`src/orchestration/__tests__/test_batch_runner.py`、`src/remediations/__tests__/test_tool_install.py`、`src/executors/__tests__/test_apply_fix_flow.py`、`src/__tests__/test_main.py`；`docs/fix-confirmation.md`、`docs/architecture.md`、`docs/execution-flow.md`、`README.md`、`third-depend/README.md` 已同步。

### 7.3 阶段 B：Ansible 编排（可选后端）

- 仅在用户明确需要大规模编排时引入，作为可选执行后端 `src/executors/ansible.py` 或 `src/orchestration/ansible_backend.py`，与 `local`/`ssh` 并存，不替换现有抽象。
- 由 `FixPlanItem` 生成 inventory 与 playbook 片段，动作定义仍唯一来源于 `remediations/`，不在 playbook 中重复维护修复命令。
- Ansible 侧同样执行白名单、风险分级、灰度与失败即停；敏感变量通过 Ansible vault 或本地文件引用，不进入仓库与结果输出。
- 因 `AGENTS.md` 当前 V1 明确不优先引入 Ansible，本阶段排在最末，需单独确认后再启动。

## 8. 模块落点与改动范围

| 分层 | 新增/修改文件 | 职责 |
| --- | --- | --- |
| 模型 | `src/core/models.py` | 追加 `K8sClusterConfig`、`ClusterInfo`、`OsProfileInfo`、`risk_level` |
| 采集 | `src/detectors/k8s_cluster.py`、`src/detectors/os_profile.py`、`src/shell/collect_system_info.sh` | 控制面 API、OS 归一化、分区/GPU/带宽/硬件采集 |
| 规则 | `src/checks/k8s_cluster/cluster_checks.py`、`src/checks/k8s_node/`、`src/checks/physical/basic_checks.py`、`src/checks/runner.py` | 集群级、节点级与主机侧规则；`build_checks_for_role` 三态语义不变 |
| 修复 | `src/remediations/fixes.py`、`src/remediations/command_policy.py` | 追加 `risk_level` 与备份回滚说明；集群级无自动修复，节点级复用已有 5 条；命令策略默认黑名单 + 白名单双控 |
| 编排 | `src/orchestration/batch_runner.py`、可选 `src/executors/ansible.py` | 批量路由、灰度、失败即停；V3 可选 Ansible 后端 |
| 服务 | `src/core/service.py` | 新增 `check_cluster()`、`build_cluster_fix_plan()`；`apply_fix()` 接入命令策略 |
| 入口 | `src/main.py` | 新增 `check-k8s` 子命令、批量参数；`plan-fix` 识别 `scope` |
| 配置 | `third-depend/k8s-cluster.example.json`、`third-depend/README.md` | 脱敏示例与配置说明 |
| 清单 | `metrics/linux-k8s-cluster-metrics.md`、`metrics/linux-k8s-node-metrics.md`、`metrics/linux-host-metrics.md` | 各层采集清单 |
| 文档 | `docs/architecture.md`、`docs/execution-flow.md`、`docs/fix-confirmation.md`、`README.md` | 同步两层架构、流程与确认策略 |

## 9. 测试策略

按 `AGENTS.md` 测试规范，测试文件放在被测模块同级 `__tests__/`：

- `src/remediations/__tests__/test_command_policy.py`：现有 5 条修复命令放行、各类黑名单命中、嵌套 `sh -c` 防绕过、白名单双控、`apply_fix` 集成拒绝。
- `src/detectors/__tests__/test_k8s_cluster.py`：两种入口形态、模拟 apiserver 响应、单项采集失败容错、缺字段容错、认证信息脱敏。
- `src/detectors/__tests__/test_os_profile.py`：debian/ubuntu/centos7/centos9/unknown 归一化与回退。
- `src/checks/k8s_cluster/__tests__/test_cluster_checks.py`：apiserver/etcd 配置与阈值、`error` + `unknown` 状态。
- `src/checks/k8s_node/__tests__/test_node_plugin_checks.py`：CNI/CRI/kubelet 协同参数一致性判定。
- `src/checks/physical/__tests__/test_basic_checks.py`、`src/checks/__tests__/test_runner.py`：多分区磁盘、GPU/带宽、硬件巡检阈值与角色装配。
- `src/core/__tests__/test_cluster_service.py`：通道 A 单独执行、`node_scope` 过滤、不可达节点降级、`plan-fix` 聚合与 `target` 保留。
- `src/orchestration/__tests__/test_batch_runner.py`：白名单与风险分级过滤、canary 与失败即停、未完成清单。
- `src/__tests__/test_main.py`：`check-k8s` 参数解析与示例配置加载。
- 最小集成验证：`FakeExecutor` 模拟 apiserver 响应 + 逐节点采集脚本输出，验证 `check-k8s → plan-fix` 与不可达节点不中断；批量修复链路用 FakeExecutor 验证路由与停止条件。

## 10. 分阶段实施

1. **阶段 0（安全性前置，已完成）**：`src/remediations/command_policy.py` 黑名单与白名单双控已接入 `apply_fix()`；SSH 密码脱敏、sysctl 配置备份回滚与 `risk_level` 分级均已落地。
2. **阶段 1（V1.5，通道 A 只读，已完成）**：配置模型 + `K8sClusterDetector` + 8 个采集组 + 9 条集群级只读规则（含 apiserver/etcd 配置检查）+ `check-k8s` 输出；支持 `master_ssh` 与 `direct_api` 两种入口，默认 `node_scope=none`。
3. **阶段 2（V1.5，通道 B 与主机增强，已完成）**：`src/core/node_targets.py` 负责 `node_scope` 枚举、`max_nodes` 校验与模板/例外凭证解析；`AgentService.check_cluster()` 逐节点复用 `check()` 并在不可达时降级记录 `nodes[].error` 与 `node_collection_errors`，`summary` 区分 `checked_nodes` / `unreachable_nodes` / `issue_nodes`；新增 `parse_cluster_check_results()` 并让 `plan-fix` 按 `scope` 分发；`resource.partition_usage` 与 `os_profile`（`src/detectors/os_profile.py`）完成多分区磁盘与 OS 差异适配。
4. **阶段 3（V2，节点插件与主机扩展，已完成）**：`src/checks/k8s_node/node_plugin_checks.py` 新增 CNI/CRI/kubelet 协同规则 4 条（`k8s.cni_plugin_config`、`k8s.cri_systemd_cgroup`、`k8s.cri_sandbox_image`、`k8s.kubelet_runtime_socket`，控制面 `pod_cidr` 经 `ExecutionContext.cluster_facts` 注入，单机无该事实时标 `unknown`）；`src/checks/physical/extended_checks.py` 新增 GPU/链路/带宽 3 条规则，`hardware_checks.py` 新增硬件巡检 5 条规则（仅物理事实装配）；`src/checks/thresholds.py` 与 `--thresholds-file` 落地可配置阈值；`src/checks/tool_whitelist.py` 落地工具缺失识别与确认提示（阶段 3 不执行安装）；`collect_system_info.sh` 扩展采集 `node_plugins`、`gpu`、`network_link`、`network_bandwidth`、`hardware`、`tools`；`metrics/` 清单同步更新。
5. **阶段 4（V2，受控批量修复，已完成）**：`src/orchestration/batch_runner.py` + `src/remediations/tool_install.py` + `src/main.py` 的 `apply-fix-cluster` 落地按 `target` 路由、低风险过滤、canary 失败即停、分批与最大失败数、`pending_items` 未完成清单、串行执行与批量审计；工具安装按 `--install-confirmed-tools` + `tool_whitelist` 双控仅安装 4 个包；单机 `apply-fix` 行为不变。
6. **阶段 5（V3，可选）**：无人值守风险分级与 Ansible 编排后端，需单独确认后启动。

## 11. 已确认的决策

1. **集群入口**：`master_ssh` 与 `direct_api` 两种都支持，默认 `auto`。
2. **节点凭证**：统一模板凭证，同时支持例外节点映射到 `third-depend/` 连接配置。
3. **默认 `node_scope`**：`none`，仅控制面；需显式设为 `all` 或 `explicit` 才扫节点。
4. **集群级修复**：维持全部只读。
5. **阈值与工具白名单**：按业务场景可配置，配置项见第 2 节与第 6 节。
6. **安全性前置**：先做命令黑名单并给出初始版本，最终支持黑名单 + 白名单双控；SSH 密码脱敏、备份回滚与风险分级已在阶段 0 落地。
7. **阶段 4 批量修复取舍**：新增 `apply-fix-cluster` 子命令（不改单机 `apply-fix`）；阶段 4 仅串行不并发；工具安装采用 `--install-confirmed-tools` + `tool_whitelist.<tool>=true` 双控、仅 4 个包、GPU 驱动不装、失败记录后继续；canary 首节点失败即停，剩余进入 `pending_items`，人工复核后重跑。
