# DevOps Agent V1

这是一个面向 physical/vm/k8s 场景的巡检、监测和自动修复 agent 项目。当前仓库已经落地的是 **V1 工程骨架**，首版重点是 **physical/vm 巡检链路**，执行方式支持：

- 本机本地执行
- 通过 SSH 远程执行
- 通过跳板机 SSH 远程执行

当前已包含 **k8s 通道 A 集群级只读检查**、按 `node_scope` 显式开启的 **通道 B 节点枚举与汇总**，以及节点插件协同、GPU/带宽与物理机硬件巡检只读规则；支持通过 `apply-fix-cluster` 进行**受控串行批量修复**（按 `target` 路由、风险过滤、灰度、失败即停）；**不包含 Ansible 编排**。

## 当前能力

V1 已支持以下主链路：

1. 采集目标主机基础信息
2. 识别操作系统和虚拟化类型
3. 执行最小规则集检查
4. 输出结构化检查结果
5. 基于检查结果生成修复计划
6. 显式确认后执行修复动作
7. 记录操作日志并沉淀经验

当前规则集主要覆盖：

- CPU 使用率检查
- 内存使用率检查
- 磁盘使用率检查（根分区，保持既有 `resource.disk_usage` 阈值不变）
- 全分区使用率检查（`resource.partition_usage`，逐非虚拟分区判定使用率与 inode，阈值 `85%` warn / `90%` fail，仅提示清理或扩容）
- 默认网络接口检查
- `net.ipv4.tcp_syncookies` 检查
- `net.ipv4.ip_forward` 检查
- GPU 健康检查（`resource.gpu_health`，NVIDIA `nvidia-smi` 温度/显存/ECC，无 GPU 时明确标记未检测）
- 网卡链路状态检查（`resource.network_link`，link 状态、双工与协商速率降级）
- 网卡带宽使用率检查（`resource.bandwidth_usage`，按接口能力计算吞吐占比）
- 物理机硬件巡检（`hardware.inventory`、`hardware.smart`、`hardware.memory_ecc`、`hardware.cpu_mce`、`hardware.ipmi`，仅物理事实装配，只读提示）
- 显式指定 `k8s-node` 时，额外检查 bridge 流量 iptables/ip6tables 与 conntrack 乱序包放行参数（均支持自动修复），以及 CNI/CRI/kubelet 协同一致性（`k8s.cni_plugin_config`、`k8s.cri_systemd_cgroup`、`k8s.cri_sandbox_image`、`k8s.kubelet_runtime_socket`，只读提示）

阈值默认值与覆盖方式见 `docs/k8s-cluster-check-design.md` 第 2 节；单机 `check` 可用可选 `--thresholds-file` 传入与集群 `thresholds` 同结构的 JSON，未传时沿用默认阈值。规则输出的 `details.thresholds` 始终记录实际生效值。`tool_whitelist.<tool>=true` 表示用户已确认该工具可安装，巡检阶段只输出缺失与确认状态；批量修复时配合 `--install-confirmed-tools` 仅自动安装 `ethtool`、`smartmontools`、`dmidecode`、`ipmitool` 对应包，GPU 驱动需人工安装。

当前采集结果还会附带：

- `target_role`：用户显式指定的目标角色，支持 `physical`、`vm`、`k8s-node`，默认 `physical`
- `environment_type`：系统探测得到的环境类型，仅表达事实，不替代 `target_role`
- `config_values`：当前值对应的配置来源线索（含 `os_release_*` 原始字段）
- `vm_insights`：VM 场景下的 CPU 类型与 NUMA 相关事实
- `os_profile`：由 `/etc/os-release` 归一化得到的 `os_family`、`os_profile`、`package_manager`；未适配发行版记 `collection_errors.os_profile=unsupported_os`
- `partitions`：`df -P`/`df -i`/`lsblk` 采集到的挂载点、设备、文件系统、使用率、inode 使用率、磁盘类型与虚拟文件系统标记
- `node_plugins`：`k8s-node` 角色下的 CNI、CRI、kubelet 事实（插件名、二进制、Pod CIDR、sandbox 镜像、cgroup 驱动、runtime socket 等）
- `gpu`、`network_link`、`network_bandwidth`：GPU 指标、网卡链路状态与吞吐采样事实
- `hardware`：物理机硬件巡检事实（资产信息、SMART、ECC、MCE、IPMI 传感器），VM 场景不采集
- `tools`：`nvidia-smi`、`ethtool`、`smartctl`、`ipmitool`、`dmidecode` 等可选工具的存在性，用于输出安装确认提示
- `collection_errors`：单项采集失败原因；采集失败不会中断流程，也不会被当作正常值判定

本地与 SSH 模式共用 `src/shell/collect_system_info.sh` 作为唯一采集逻辑来源，SSH 模式以内联命令执行该脚本，不向远端写入临时文件。

## 环境要求

- Python 3.11
- Bash
- Linux 目标主机
- 远程执行时，使用 SSH 密码认证

## 重要说明

当前 `check` 命令的目标系统默认是 **Linux**。

如果在 macOS 开发机上直接执行本地巡检，例如当前这台机器，会得到类似错误：

```text
暂不支持的操作系统: Darwin
```

这属于当前 V1 的预期行为，不是异常实现错误。

## 目录说明

主要目录如下：

- `src/`：源码目录
- `src/core/`：领域模型、异常、主服务编排
- `src/executors/`：本地/SSH 执行器
- `src/detectors/`：系统识别与环境采集
- `src/checks/`：巡检规则
- `src/remediations/`：修复动作定义
- `src/orchestration/`：受控批量修复编排（后续 Ansible 后端预留）
- `src/storage/`：日志、经验、连接、模型配置读写
- `src/shell/`：可复用 shell 脚本
- `metrics/`：按 OS 和角色维护的采集指标清单
- `docs/`：文档目录
- `plan/`：阶段计划
- `models/`：模型配置
- `experience/`：经验沉淀
- `oplog/`：操作日志
- `third-depend/`：外部连接配置

## 测试

当前仓库可以直接运行单元测试：

```bash
python3 -m unittest discover -s src -t .
```

这是当前实现时实际验证通过的命令。

## 使用方式

### 1. 执行本地巡检

```bash
python3 -m src.main check --mode local --output /tmp/devops-agent-check.json
```

说明：

- 该命令适用于 Linux 本机
- 输出文件为检查结果 JSON
- 可选 `--thresholds-file <path>` 覆盖阈值（JSON，键与集群配置 `thresholds` 一致，如 `{"disk_usage_percent": {"warn": 70, "fail": 80}}`），不影响已有参数默认行为
- 在非 Linux 本机上会直接报“不支持当前操作系统”

### 2. 执行 SSH 远程巡检

```bash
python3 -m src.main check \
  --mode ssh \
  --target 10.0.0.2 \
  --user root \
  --port 22 \
  --password 'rootpass' \
  --target-role physical \
  --output /tmp/devops-agent-check.json
```

说明：

- 连接时默认接受主机指纹提示
- 当前实现优先保证先完成连接，再执行目标命令
- 如果远端命令包含 `sudo`，会自动按密码方式完成提权
- 系统信息采集在 SSH 模式下使用内联命令，不会向远端写入临时脚本文件
- 单个采集项失败不会中断整个采集流程，对应字段会回落为默认值，并在结果中的 `collection_errors` 里记录原因
- 采集不仅包含当前生效值，也会补充相关配置文件中的来源信息

### 3. 使用连接文件执行 SSH 巡检

先在 `third-depend/` 下准备连接配置，例如 `third-depend/ssh-target.json`：

```json
{
  "mode": "ssh",
  "host": "10.0.0.2",
  "user": "root",
  "port": 22,
  "password": "rootpass",
  "jump_host": {
    "host": "10.0.0.1",
    "user": "jump",
    "port": 2222,
    "password": "jumppass"
  }
}
```

然后执行：

```bash
python3 -m src.main check \
  --mode ssh \
  --connection-file ssh-target.json \
  --target-role physical \
  --output /tmp/devops-agent-check.json
```

### 4. 显式指定 physical/vm/k8s node 角色

物理机巡检示例：

```bash
python3 -m src.main check \
  --mode ssh \
  --target 10.0.0.2 \
  --user root \
  --port 22 \
  --password 'rootpass' \
  --target-role physical \
  --output /tmp/devops-agent-physical-check.json
```

虚拟机巡检示例：

```bash
python3 -m src.main check \
  --mode ssh \
  --target 10.0.0.3 \
  --user root \
  --port 22 \
  --password 'rootpass' \
  --target-role vm \
  --output /tmp/devops-agent-vm-check.json
```

说明：

- `physical` 表示物理机宿主机
- `vm` 表示虚拟机来宾机
- 两者采集指标不完全一致，`vm` 会补充 `vm_insights` 中的 CPU 类型和 NUMA 事实

只有显式传入 `--target-role k8s-node` 时，才会额外采集 Kubernetes Node 相关参数并启用对应的最小网络参数规则：

```bash
python3 -m src.main check \
  --mode ssh \
  --target 10.0.0.2 \
  --user root \
  --port 22 \
  --password 'rootpass' \
  --target-role k8s-node \
  --output /tmp/devops-agent-k8s-node-check.json
```

当前最小清单见：

- [Linux 宿主机清单](/Users/chunliu/work/github/devops-agent/metrics/linux-host-metrics.md)
- [Linux K8s Node 清单](/Users/chunliu/work/github/devops-agent/metrics/linux-k8s-node-metrics.md)
- [Linux VM 附加清单](/Users/chunliu/work/github/devops-agent/metrics/linux-vm-metrics.md)

## 执行 k8s 集群巡检（通道 A + 可选通道 B）

先在 `third-depend/` 下按 `third-depend/k8s-cluster.example.json` 准备集群配置（真实配置不入库），然后执行：

```bash
python3 -m src.main check-k8s \
  --config k8s-cluster.json \
  --output /tmp/devops-agent-k8s-cluster.json
```

说明：

- 支持 `master_ssh`（复用 SSH 登录 master，读取 kubeconfig 认证信息并调用 apiserver）与 `direct_api`（凭证来自 `api_token_ref` 文件引用或 `env:VAR` 环境变量引用），`auto` 按是否配置 `master` 选择入口
- 默认 `node_scope=none`，只产出 9 条集群级只读规则，不修改集群配置
- 单个采集组失败记入 `collection_errors`，相关规则输出 `error` 状态与 `suggested_fix=unknown`，不中断整体巡检
- `node_scope=all` 时从集群节点列表枚举全部节点，`node_scope=explicit` 按 `explicit_nodes`（节点名或 IP）过滤；超过 `max_nodes`（默认 50）直接报错要求显式调整配置
- 节点默认使用 `node_ssh_template` 统一 SSH 凭证（支持 `password_ref` 引用 `env:VAR` 或 `third-depend/` 下文件，避免明文入库），`node_credential_exceptions` 按节点名映射到 `third-depend/` 连接配置文件时优先使用例外配置
- 每个节点复用单机 `check()` 与 `k8s-node` 规则集；不可达节点在 `nodes[].error` 与 `node_collection_errors` 中记录脱敏后的错误，`check` 为 `null`，其余节点继续检查；`summary` 区分 `checked_nodes`、`unreachable_nodes`、`issue_nodes`
- 输出的 `results` 与 `nodes[].check.results` 可直接作为 `plan-fix` 输入；集群级规则全部只读，节点级修复计划保留节点 IP 作为 `target`，可用单机 `apply-fix` 逐节点执行，或使用 `apply-fix-cluster` 按配置批量路由执行
- 集群配置中的 `thresholds` 对集群级与节点级规则统一生效，`tool_whitelist` 记录缺失工具确认状态（批量修复时配合 `--install-confirmed-tools` 安装已确认工具包）；控制面采集到的 `pod_cidr` 会传递给节点级 CNI 规则做一致性比对

## 生成修复计划

在 `check` 成功生成结果文件后，执行：

```bash
python3 -m src.main plan-fix \
  --input /tmp/devops-agent-check.json \
  --output /tmp/devops-agent-fix-plan.json
```

输出文件中会包含 `fix_plan` 列表。

## 执行修复计划

执行修复前必须显式确认：

```bash
python3 -m src.main apply-fix \
  --mode local \
  --input /tmp/devops-agent-fix-plan.json \
  --output /tmp/devops-agent-fix-result.json \
  --confirm
```

如果是 SSH 目标，可以改为：

```bash
python3 -m src.main apply-fix \
  --mode ssh \
  --target 10.0.0.2 \
  --user root \
  --password 'rootpass' \
  --input /tmp/devops-agent-fix-plan.json \
  --output /tmp/devops-agent-fix-result.json \
  --confirm
```

说明：

- 未携带 `--confirm` 时，命令会拒绝执行
- 执行前校验整份计划：黑名单与白名单双控，仅允许 `remediations/` 中已定义的完整修复命令
- 当前自动修复覆盖 5 个 sysctl 项：`net.ipv4.tcp_syncookies`、`net.ipv4.ip_forward`，以及 `k8s-node` 场景下的 `net.bridge.bridge-nf-call-iptables`、`net.bridge.bridge-nf-call-ip6tables`、`net.netfilter.nf_conntrack_tcp_be_liberal`
- 修复执行时先将 `/etc/sysctl.conf` 与 `/etc/sysctl.d/99-devops-agent.conf` 备份为 `<原路径>.devops-agent.bak`，再立即生效并持久化（写入 `/etc/sysctl.d/99-devops-agent.conf`，并清理 `/etc/sysctl.conf` 中的同名配置项），保证重启后仍保留
- 修复计划与操作日志记录 `risk_level`（`low`/`medium`/`high`）、`backup_files` 和 `rollback_command`；需要回滚时按 `rollback_command` 恢复备份文件与 sysctl 生效值，执行前请人工确认
- 修复失败时会立即停止
- SSH 场景下，`sudo` 会通过密码自动提权；密码在 `CommandResult`、操作日志、经验记录和结果 JSON 中统一脱敏

## 批量执行集群修复计划

集群巡检生成聚合 `plan-fix` 后，可按集群配置对多个节点受控串行执行：

```bash
python3 -m src.main apply-fix-cluster \
  --config k8s-cluster.json \
  --input /tmp/devops-agent-fix-plan.json \
  --output /tmp/devops-agent-batch-result.json \
  --confirm
```

说明：

- `--confirm` 始终必填；节点凭证复用集群配置的 `node_ssh_template` 与 `node_credential_exceptions`
- `--unattended`：无人值守模式，仅执行 `risk_level=low` 的白名单项，其余进入 `skipped_items`（原因 `risk_level_not_allowed`）；显式 `--confirm` 模式不按风险等级拦截
- `--canary`：首个节点作为灰度执行，成功则继续剩余节点；失败立即停止，剩余节点进入 `pending_items`，需人工复核后重跑
- `--batch-size N`：每批节点数，`0` 表示不拆分；当前固定串行执行，不做并发
- `--max-failure N`：允许的最大失败节点数（默认 `1`），达到后停止，未执行节点与条目进入 `pending_items`
- `--install-confirmed-tools`：需同时提供 `--check-result <check-k8s 输出>`，仅安装 `tool_whitelist.<tool>=true` 且缺失的 `ethtool`、`smartctl`、`dmidecode`、`ipmitool`；`nvidia-smi`/`rocm-smi` 不自动安装；单个安装失败记录到 `tool_install.failed` 后继续修复
- 执行前先校验整份计划，命中黑名单或白名单外命令直接拒绝且无任何执行；输出包含 `summary`、`tool_install`、`nodes`、`skipped_items`、`pending_items`，摘要另行写入 `oplog/modify-apply-fix-batch-*.log`

## 输出与记录

- 巡检结果：由 `--output` 指定 JSON 文件
- 修复计划：由 `--output` 指定 JSON 文件
- 修复结果：由 `--output` 指定 JSON 文件
- 操作日志：写入 `oplog/modify-*.log`
- 经验沉淀：写入 `experience/*.exp`

## 相关文档

- [架构说明](/Users/chunliu/work/github/devops-agent/docs/architecture.md)
- [执行流程](/Users/chunliu/work/github/devops-agent/docs/execution-flow.md)
- [规则编写规范](/Users/chunliu/work/github/devops-agent/docs/rule-guidelines.md)
- [修复确认流程](/Users/chunliu/work/github/devops-agent/docs/fix-confirmation.md)

## 当前边界

当前 V1 仍然是第一阶段实现，边界如下：

- 只支持 Linux 目标系统
- 实现 physical/vm 基础规则集（含全分区使用率、OS profile 归一化、GPU/带宽与硬件巡检），以及 k8s-node 最小必需网络参数与 CNI/CRI/kubelet 协同规则
- 只支持本地执行和 SSH/跳板 SSH 执行
- 不支持 Ansible 编排
- k8s 巡检支持通道 A（集群级只读，两种入口）与显式开启的通道 B（节点枚举、逐节点复用单机巡检、不可达降级与聚合修复计划），默认 `node_scope=none`
- 支持 `apply-fix-cluster` 受控串行批量修复（按 target 路由、低风险过滤、canary、分批、失败即停、未完成清单）；单机 `apply-fix` 行为保持不变，暂不支持并发执行与 Ansible 编排
- 工具白名单仅在批量修复显式开启 `--install-confirmed-tools` 时安装 4 个已确认包，GPU 驱动不自动安装；AMD GPU 仅检测并提示缺少 `rocm-smi` 或不支持指标解析，指标判定以 NVIDIA 为主

后续可以继续沿着已有骨架扩展到更多规则、更多修复项，以及 k8s 检查能力。
