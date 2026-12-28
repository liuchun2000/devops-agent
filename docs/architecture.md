# DevOps Agent V1 架构说明

## 总体结构

V1 采用统一执行框架，分为以下层次：

- `src/main.py`：CLI 入口，负责 `check`、`check-k8s`、`plan-fix`、`apply-fix`、`apply-fix-cluster` 参数解析和命令分发
- `src/core/`：领域模型、异常、主服务编排；`node_targets.py` 负责通道 B 节点枚举与凭证模板/例外解析
- `src/executors/`：本地执行与 SSH/跳板执行抽象，SSH 默认走密码认证
- `src/detectors/`：系统识别与环境采集；`os_profile.py` 将 `/etc/os-release` 归一化为 OS 画像，`k8s_cluster.py` 采集集群控制面事实
- `src/checks/`：规则定义与规则执行（`k8s_cluster/` 为集群级只读规则，`k8s_node/` 为节点插件协同规则）；`thresholds.py` 统一默认阈值与覆盖值解析，`tool_whitelist.py` 汇总缺失工具与确认状态；`physical/extended_checks.py` 与 `physical/hardware_checks.py` 承载 GPU/带宽与硬件巡检只读规则
- `src/remediations/`：修复动作定义；`command_policy.py` 黑名单+白名单双控（含受控工具安装命令），`tool_install.py` 定义可自动安装的 4 个工具包与包管理器命令映射
- `src/orchestration/`：受控批量修复编排（`batch_runner.py`：目标路由、风险过滤、灰度、分批、失败即停、工具安装编排、批量审计；后续 Ansible 后端预留）
- `src/storage/`：日志、经验、连接、模型配置读写
- `src/shell/`：可复用 shell 采集脚本，`collect_system_info.sh` 是 local 与 SSH 模式共用的唯一采集逻辑来源；`collect_k8s_cluster.sh` 用于集群控制面采集

## 主流程

1. CLI 接收 `check`、`check-k8s`、`plan-fix`、`apply-fix`、`apply-fix-cluster` 命令。
2. 根据执行模式构造执行器。
3. 系统识别模块采集主机信息。
4. 规则模块输出结构化检查结果。
5. 修复模块根据结果生成修复计划。
6. 在显式确认后执行修复动作。
7. 操作日志写入 `oplog/`，经验记录写入 `experience/`。

## 设计原则

- 检查与修复解耦。
- 规则层不直接执行修复。
- 大模型能力预留但不进入核心判定回路。
- 仅支持 Linux 主机，本地与 SSH 两种执行方式。
- SSH 连接默认自动接受主机指纹提示，jumpserver 场景通过双段密码登录完成转发。
- SSH 模式下的系统采集使用内联命令执行，避免向远端写入脚本文件。
- `target_role` 表示用户显式指定的目标角色，驱动规则集装配；`environment_type` 表示系统探测得到的环境类型，用于表达事实，不替代 `target_role`。
- 采集单项失败记录在 `collection_errors`，规则层据此输出 `error` 状态与 `suggested_fix=unknown`，不将失败回落值当作正常值判定。
- 修复命令采用黑名单与白名单双控，动作附带 `risk_level`、修改前备份与回滚命令；SSH 密码等敏感字段在命令结果、日志、经验与结果 JSON 输出前脱敏。
- K8s 集群巡检分两层：通道 A 为单 master 或直连 API 的 9 条集群级只读规则；通道 B 在 `node_scope=all/explicit` 时从集群节点列表枚举节点，按 `node_ssh_template` + `node_credential_exceptions` 构造 SSH 目标并复用单机 `check()` 与 `k8s-node` 规则集，不可达节点降级记录不影响其他节点与集群级结论。
- 集群结果由 `parse_cluster_check_results()` 聚合 `results` 与 `nodes[].check.results`，节点级修复计划保留节点 IP 作为 `target`；`plan-fix` 按 `scope=k8s-cluster` 自动分发。
- 主机侧增强：`resource.partition_usage` 逐非虚拟分区判定使用率与 inode（不改动 `resource.disk_usage` 既有语义）；`os_profile` 仅用于命令回退与后续包管理器适配，规则阈值与判定逻辑保持 OS 无关。
- 阈值统一从 `ExecutionContext.thresholds` 读取（`check` 由 `--thresholds-file` 注入，`check-k8s` 由集群配置 `thresholds` 注入），规则 `details.thresholds` 输出实际生效值；巡检阶段 `tool_whitelist` 仅输出缺失工具与确认状态，批量修复阶段配合 `--install-confirmed-tools` 安装已确认包。
- 节点插件协同规则（CNI/CRI/kubelet）在 `k8s-node` 角色追加装配；`ExecutionContext.cluster_facts` 传递控制面 `pod_cidr` 供 CNI 规则比对，单机执行时该部分标记 `unknown`。GPU/带宽规则对所有角色生效，硬件巡检规则仅在物理事实下装配（`build_checks_for_role` 按角色与探测到的 `environment_type` 过滤）。
- 批量修复由 `src/orchestration/batch_runner.py` 编排：整份计划预校验命令策略 → 按 `target` 分组并复用 `node_targets.build_node_target` 解析凭证 → `--unattended` 过滤非 `low` 项 → 可选工具安装 → `apply_fix_node()` 复用 `AgentService` 单条执行逻辑（不复制执行与日志代码）→ canary/分批/最大失败数控制 → 汇总逐节点结果、`skipped_items`、`pending_items` 并写批量审计日志；固定串行，单机 `apply_fix()` 契约不变。
